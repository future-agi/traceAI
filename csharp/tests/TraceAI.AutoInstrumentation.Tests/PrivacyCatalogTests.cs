using System.Diagnostics;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using OpenTelemetry;
using OpenTelemetry.Exporter;
using OpenTelemetry.Resources;
using OpenTelemetry.Trace;
using TraceAI.AutoInstrumentation.Wire;
using Xunit;

namespace TraceAI.AutoInstrumentation.Tests;

public class PrivacyCatalogTests : InitIsolation
{
    private static string Shipping(string name)=>Path.Combine(WireFixtureTests.Repo,"csharp/src/TraceAI.AutoInstrumentation/Wire",name);
    private static AutoConfig Config()=>new(new AutoOptions { ApiKey="explicit-api-key",SecretKey="explicit-secret-key",ConfigFile=Path.Combine(WireFixtureTests.Repo,"csharp/absent.toml") });
    [Fact]
    public void ShippingPrivacyCatalogAndFixturesAreByteIdenticalAndCatalogIsEmbedded()
    {
        foreach(string name in new[] { "privacy.json","privacy-fixtures.json" })
            Assert.Equal(File.ReadAllBytes(Path.Combine(WireFixtureTests.Repo,"spec/auto-instrumentation",name)),File.ReadAllBytes(Shipping(name)));
        using var resource=typeof(WirePrivacy).Assembly.GetManifestResourceStream("TraceAI.AutoInstrumentation.Wire.privacy.json")!;
        using var memory=new MemoryStream(); resource.CopyTo(memory);
        Assert.Equal(File.ReadAllBytes(Shipping("privacy.json")),memory.ToArray());
    }
    private static JsonNode? Actual(JsonNode value,string path,Dictionary<string,PrivacyCatalog.Hint>? hints,string[] secrets,bool framed)
    {
        if(value is JsonObject or JsonArray)
        {
            string clean=(string)WirePrivacy.ExportScrub(value,secrets,path,hints,framed);
            return clean.StartsWith('<')?JsonValue.Create(clean):JsonNode.Parse(clean);
        }
        if(WireCore.S(value) is {} text) return JsonValue.Create(WirePrivacy.ExportScrubString(text,secrets,path,hints,framed));
        object scalar=value.GetValueKind()==JsonValueKind.Number?value.GetValue<double>():value.GetValue<bool>();
        return JsonSerializer.SerializeToNode(WirePrivacy.Scrub(scalar,secrets,path,hints,framed));
    }
    [Fact]
    public void EverySpecPrivacyFixturePassesProductionBoundaryAndIsIdempotent()
    {
        var bundle=JsonNode.Parse(File.ReadAllText(Shipping("privacy-fixtures.json")))!;
        var catalog=JsonNode.Parse(File.ReadAllText(Shipping("privacy.json")))!;
        // Catalog version 4: the credential pair rule, the URL fragment, second '?' and path pairs, the
        // vocabulary words, map keys and the name depth budget. Every case runs; there is no SDK-specific
        // expectation and no skip list.
        Assert.Equal(4,catalog["version"]!.GetValue<int>());
        Assert.Equal(4,bundle["catalog_version"]!.GetValue<int>());
        var cases=bundle["cases"]!.AsArray();
        Assert.True(cases.Count>=7887,$"{cases.Count} cases");
        var failures=new List<string>();
        foreach(var fixture in cases)
        {
            var input=fixture!["input"]!; string path=input["path"]!.GetValue<string>();
            var siblings=input["siblings"] as JsonObject;
            var hints=siblings==null?null:PrivacyCatalog.IndexHints(siblings.Select(p=>new KeyValuePair<string,object?>(p.Key,p.Value)));
            var secrets=(input["known_secrets"] as JsonArray)?.Select(n=>n!.GetValue<string>()).ToArray()??[];
            bool framed=input["site"]!.GetValue<string>()!="free_text_urls";
            try
            {
                JsonNode? actual=Actual(input["value"]!,path,hints,secrets,framed);
                if(!JsonNode.DeepEquals(fixture["expected"],actual))
                    failures.Add(fixture["name"]+": expected "+fixture["expected"]!.ToJsonString()+" actual "+actual?.ToJsonString());
                else if(actual!=null&&!JsonNode.DeepEquals(actual,Actual(actual,path,hints,secrets,framed))) failures.Add(fixture["name"]+": non-idempotent");
            }
            catch(Exception error) { failures.Add(fixture["name"]+": "+error.GetType().Name); }
        }
        Assert.True(failures.Count==0,$"{failures.Count}/{cases.Count} failures\n"+string.Join('\n',failures.Take(30)));
    }
    private const string Mask="<redacted>", Fable="FABLE/123", EscapedQuery=@"go https:\/\/h.invalid\/p?";
    private static IEnumerable<(string Label,string Text,string? Clean,string? Secret)> SpellingCases()
    {
        yield return ("mixed-escape","pre \"F\\u0041BLE\\/123\" post","pre \""+Mask+"\" post",Fable);
        yield return ("backslash-quoted","pre \\\"FABLE\\/123\\\" post","pre \\\""+Mask+"\\\" post",Fable);
        yield return ("unicode-escape",@"xF\u0041BLE/123y","x"+Mask+"y",Fable);
        yield return ("surrogate-pair",@"xFABLE\uD83D\uDE80123y","x"+Mask+"y","FABLE\U0001f680123");
        yield return ("quote-backslash","xFABLE\\\"\\\\123y","x"+Mask+"y","FABLE\"\\123");
        yield return ("public-escape-beside-hit","\"a\\/b\" F\\u0041BLE\\/123","\"a\\/b\" "+Mask,Fable);
        yield return ("unpaired-high-surrogate",@"x\uD83D\u0046ABLE\/123y",@"x\uD83D"+Mask+"y",Fable);
        yield return ("unpaired-low-surrogate",@"x\uDE80F\u0041BLE\/123y",@"x\uDE80"+Mask+"y",Fable);
        yield return ("invalid-escape",@"x\qF\u0041BLE\/123y",@"x\q"+Mask+"y",Fable);
        yield return ("truncated-escape",@"x\u12F\u0041BLE\/123y",@"x\u12"+Mask+"y",Fable);
        yield return ("userinfo",@"go https:\/\/user:pass@host/ now",@"go https:\/\/"+Mask+"@host/ now",null);
        yield return ("userinfo-escaped-colon-at",@"go HTTPS:\/\/al\u003Apw\u0040h.invalid\/p now",@"go HTTPS:\/\/"+Mask+@"\u0040h.invalid\/p now",null);
        yield return ("query-value",EscapedQuery+@"s\u0076=demo&model=ok#f",EscapedQuery+@"s\u0076="+Mask+"&model=ok#f",null);
        yield return ("control-double-escaped",@"a FABLE\\/123 b F\\u0041BLE/123 c",null,Fable);
        yield return ("control-case",@"fABLE\/123 and F\u0061BLE\/123",null,Fable);
        yield return ("control-double-escaped-url",@"go https:\\/\\/user:pass@host/ now",null,null);
        yield return ("control-userinfo-name-only",@"go https:\/\/name@h.invalid\/p now",null,null);
        yield return ("control-plain-backslashes",@"C:\temp\new folder\q.txt and https:\/\/example.invalid\/docs?page=2",null,Fable);
        string names=string.Concat(Enumerable.Repeat(@"0\u002e",31));
        yield return ("control-budget-at-max",EscapedQuery+names+"field=demo now",null,null);
        yield return ("budget-over-max",EscapedQuery+names+@"0\u002efield=demo now",Mask,null);
    }
    public static IEnumerable<object[]> EscapedSpellings()
    {
        foreach(var (label,text,clean,secret) in SpellingCases())
            foreach(var site in new[] { "prose","json" })
                yield return ["escaped-spelling-"+label+"-"+site,text,clean??text,secret??""];
    }
    [Fact]
    public void CatalogSpellingEditsMatchTheLogicalStrings()
    {
        foreach(var (label,text,clean,secret) in SpellingCases())
        {
            string[] snapshot=secret==null?[]:[secret];
            string Edit(string value)=>PrivacyCatalog.ApplyEdits(value,PrivacyCatalog.EscapedSpellingEdits(value,snapshot,new()));
            if(label=="budget-over-max") Assert.Throws<PrivacyPathBudgetException>(()=>Edit(text));
            else
            {
                string actual=Edit(text);
                Assert.Equal(clean??text,actual);
                Assert.Equal(actual,Edit(actual));
            }
        }
    }
    [Theory]
    [MemberData(nameof(EscapedSpellings))]
    public void EscapedSpellingsAtExport(string name,string input,string expected,string secret)
    {
        string[] snapshot=secret.Length==0?[]:[secret];
        if(name.EndsWith("-prose",StringComparison.Ordinal))
        {
            string Export(string text)=>WirePrivacy.ExportScrubString(text,snapshot,framed:false);
            string actual=Export(input);
            Assert.Equal(expected,actual);
            Assert.Equal(actual,Export(actual));
        }
        else
        {
            string Export(JsonNode node)=>(string)WirePrivacy.ExportScrub(node,snapshot);
            string actual=Export(new JsonObject { ["message"]=input });
            if(name=="escaped-spelling-budget-over-max-json")
            {
                Assert.Equal(Mask,actual); // Withhold the enclosing value, not just the message.
                Assert.Equal(actual,WirePrivacy.ExportScrubString(actual,snapshot));
            }
            else
            {
                Assert.Equal(expected,JsonNode.Parse(actual)!["message"]!.GetValue<string>());
                Assert.Equal(actual,Export(JsonNode.Parse(actual)!));
            }
        }
    }
    [Theory]
    [InlineData("escaped-spelling-map-key",false)]
    [InlineData("escaped-spelling-key-collision",true)]
    public void EscapedSpellingKeysAreEditedBeforeCollisionResolution(string name,bool collision)
    {
        string key=Mask+" note";
        var obj=new JsonObject { [@"F\u0041BLE\/123 note"]="keep",["model"]="keep" };
        if(collision) obj[key]="other";
        string Export(JsonNode node)=>(string)WirePrivacy.ExportScrub(node,[Fable]);
        string actual=Export(obj);
        var want=new JsonObject { [key]=collision?Mask:"keep",["model"]="keep" };
        Assert.True(JsonNode.DeepEquals(want,JsonNode.Parse(actual)),name);
        Assert.Equal(actual,Export(JsonNode.Parse(actual)!));
    }
    // The reference's escaped-spelling-joined-* goldens (generate_privacy_fixtures.py: joined edits, the overlap union and the
    // fail-closed rule for a URL token whose rewrite has no position record). Synthetic secrets. Each row is pinned in prose
    // (free_text_urls, unframed) and at a JSON site ({"message": text} at response_body), and a second export is byte-identical.
    private const string JoinedLong="ABCDEFGHIJ", JoinedShort="J0123456", PathUrl="https://h.invalid/ABCDEFGHIJ0123456/password=TAILP/b";
    // One backslash: the texts below are built from it, as the reference builds them (bs + "u0041" is an escaped 'A').
    private const string Bs="\\", JoinedEscaped=Bs+"u0041BCDEFGHIJ0123456 x";
    private static IEnumerable<(string Label,string Text,string Clean,string[] Secrets)> JoinedCases()
    {
        // Joined edits: an escaped spelling that a raw hit of another registered secret shares text with is one placeholder.
        yield return ("end",JoinedEscaped,Mask+" x",new[] { JoinedLong,JoinedShort });
        yield return ("start","56789ABCDEFGH"+Bs+"u0049J x",Mask+" x",new[] { JoinedLong,"56789ABC" });
        yield return ("inside","x "+Bs+"u0041BCDEFGHIJK"+Bs+"u004C y","x "+Mask+" y",new[] { "ABCDEFGHIJKL","CDEFGHIJ" });
        yield return ("two-escaped",Bs+"u0041BCDEFGHIJKLMNO"+Bs+"u0050 z",Mask+" z",new[] { "ABCDEFGH","EFGHIJKL","IJKLMNOP" });
        yield return ("control-adjacent",Bs+"u0041BCDEFGHIJKLMNOP z",Mask+Mask+" z",new[] { "ABCDEFGH","IJKLMNOP" });
        yield return ("control-no-backslash",JoinedLong+" then "+JoinedShort+" x",Mask+" then "+Mask+" x",new[] { JoinedLong,JoinedShort });
        // The overlap union: each run of overlapping occurrences (raw or escaped, self-overlapping included) is ONE placeholder;
        // runs that only touch stay apart; the pair rule reads the names it read before the union.
        yield return ("raw-overlap","ABCDEFGHIJ0123456 x",Mask+" x",new[] { JoinedLong,JoinedShort });
        yield return ("raw-three","ABCDEFGHIJKLMNOPQRST z",Mask+" z",new[] { "ABCDEFGH","FGHIJKLMNO","MNOPQRST" });
        yield return ("raw-self","ABABABABAB q",Mask+" q",new[] { "ABABABAB" });
        yield return ("pair-protect-1","D1XDZ11Bauth=TAILV6",Mask+"th="+Mask,new[] { "XDZ11Bau","D1XDZ11B" });
        yield return ("pair-protect-2","note YXXBDC1api_key: TAILV43 tail","note "+Mask+" "+Mask,new[] { "api_key:","YXXBDC1ap" });
        yield return ("raw-escaped","ABCDEFGHIJKLMNO"+Bs+"u0050QRST z",Mask+" z",new[] { "ABCDEFGHIJ","HIJKLMNO","MNOPQRST" });
        yield return ("control-raw-touching","ABCDEFGHIJK0123456 x",Mask+Mask+" x",new[] { JoinedLong,"K0123456" });
        // Exact-run mapping: URL path-pair rewrites record source positions, so only the secret run is redacted.
        yield return ("url-path-run","see "+PathUrl+" next","see https://h.invalid/"+Mask+"/password="+Mask,new[] { JoinedLong,JoinedShort });
    }
    public static IEnumerable<object[]> JoinedRows()
    {
        foreach(var (label,text,clean,secrets) in JoinedCases())
            foreach(var site in new[] { "prose","json" })
                yield return ["escaped-spelling-joined-"+label+"-"+site,text,clean,secrets];
    }
    private static string ExportProse(string text,string[] secrets)=>WirePrivacy.ExportScrubString(text,secrets,framed:false);
    private static string ExportJson(JsonNode node,string[] secrets)=>(string)WirePrivacy.ExportScrub(node,secrets);
    [Theory]
    [MemberData(nameof(JoinedRows))]
    public void JoinedEditsAndOverlapUnionMatchTheReferenceGoldens(string name,string input,string expected,string[] secrets)
    {
        if(name.EndsWith("-prose",StringComparison.Ordinal))
        {
            string actual=ExportProse(input,secrets);
            Assert.Equal(expected,actual);
            Assert.Equal(actual,ExportProse(actual,secrets));
        }
        else
        {
            string actual=ExportJson(new JsonObject { ["message"]=input },secrets);
            Assert.True(JsonNode.DeepEquals(new JsonObject { ["message"]=expected },JsonNode.Parse(actual)),name+": "+actual);
            Assert.Equal(actual,ExportJson(JsonNode.Parse(actual)!,secrets));
        }
    }
    [Fact]
    public void AWholeUrlValueWhoseRewriteHasNoPositionRecordIsOnePlaceholderWhenARunMeetsIt()
    {
        string[] secrets=[JoinedLong,JoinedShort];
        // escaped-spelling-joined-url-whole-value-run-prose: the URL is the whole text, one URL token in prose.
        string prose=ExportProse(PathUrl,secrets);
        Assert.Equal("https://h.invalid/"+Mask+"/password="+Mask,prose);
        Assert.Equal(prose,ExportProse(prose,secrets));
        // escaped-spelling-joined-url-whole-value-run-json: a whole URL value at a framed site.
        string json=ExportJson(new JsonObject { ["url"]=PathUrl },secrets);
        Assert.True(JsonNode.DeepEquals(new JsonObject { ["url"]="https://h.invalid/"+Mask+"/password="+Mask+"/b" },JsonNode.Parse(json)),json);
        Assert.Equal(json,ExportJson(JsonNode.Parse(json)!,secrets));
    }
    [Theory]
    [InlineData("escaped-spelling-joined-map-key",JoinedEscaped)]
    [InlineData("escaped-spelling-joined-raw-overlap-map-key","ABCDEFGHIJ0123456 x")]
    public void JoinedEditsAndOverlapUnionApplyToMapKeys(string name,string key)
    {
        string[] secrets=[JoinedLong,JoinedShort];
        string actual=ExportJson(new JsonObject { [key]="keep",["model"]="keep" },secrets);
        Assert.True(JsonNode.DeepEquals(new JsonObject { [Mask+" x"]="keep",["model"]="keep" },JsonNode.Parse(actual)),name+": "+actual);
        Assert.Equal(actual,ExportJson(JsonNode.Parse(actual)!,secrets));
    }
    [Fact]
    public void ASecondExportHidesEverythingTheFirstHidAndMayHideMore()
    {
        // The reference's fixed monotonic case: the pair rule reads "monkey" (an excluded name) before the union shortens it, and a
        // second export reads "key" and hides its value. The third export changes nothing.
        string[] secrets=["ABCDEFGH","DEFGHmon"];
        string once=ExportProse("ABCDEFGHmonkey=val",secrets);
        Assert.Equal(Mask+"key=val",once);
        string twice=ExportProse(once,secrets);
        Assert.Equal(Mask+"key="+Mask,twice);
        Assert.Equal(twice,ExportProse(twice,secrets));
    }
    [Theory]
    [InlineData("password=TOPSECRET",new[]{"password="},Mask+Mask)]
    [InlineData("password=TOPSECRET",new[]{"password"},Mask+"="+Mask)]
    [InlineData("password = TOPSECRET",new[]{"password ="},Mask+" "+Mask)]
    [InlineData("api_key_ABCDEFGH=TOPSECRET",new[]{"ABCDEFGH"},"api_key_"+Mask+"="+Mask)]
    [InlineData("cfg \"password\"=TOPSECRET",new[]{"\"password\"="},"cfg "+Mask+Mask)]
    [InlineData("cfg api_key%3DTOPSECRET",new[]{"api_key%3D"},"cfg "+Mask+Mask)]
    [InlineData("password=TOPSECRET",new[]{"password=TOP"},Mask)]
    [InlineData("a=1 password=TOPSECRET",new[]{"password=","d=TOPSEC"},"a=1 "+Mask)]
    [InlineData(@"password\u003dTOPSECRET",new[]{"password"},Mask+@"\u003d"+Mask)]
    [InlineData(@"password\u003dTOPSECRET",new[]{@"password\u003d"},Mask+Mask)]
    [InlineData("model_name=keepvalue",new[]{"model_name="},Mask+"keepvalue")]
    public void SecretEndingAtPairSeparatorNeverExposesValue(string input,string[] secrets,string expected)
    {
        string once=ExportProse(input,secrets);
        Assert.Equal(expected,once);
        Assert.Equal(once,ExportProse(once,secrets));
    }
    [Fact]
    public void OverlapUnionIsChargedOnceWhenARunHoldsTwoOccurrences()
    {
        static PrivacyCatalog.Budget Left(int remaining) { var budget=new PrivacyCatalog.Budget(); budget.Text(PrivacyCatalog.MaxText-remaining); return budget; }
        string[] overlap=[JoinedLong,JoinedShort], touchingSecrets=[JoinedLong,"K0123456"];
        const string raw="ABCDEFGHIJ0123456 x", touching="ABCDEFGHIJK0123456 x", escaped=JoinedEscaped;
        // A run of two raw occurrences: the text's length once.
        Assert.Equal(Mask+" x",PrivacyCatalog.Text(raw,overlap,false,budget:Left(raw.Length)));
        Assert.Throws<InvalidDataException>(()=>PrivacyCatalog.Text(raw,overlap,false,budget:Left(raw.Length-1)));
        // Runs of one occurrence each: no charge.
        Assert.Equal(Mask+Mask+" x",PrivacyCatalog.Text(touching,touchingSecrets,false,budget:Left(0)));
        // A text with a backslash: the joined-edits read, then the union (a run of an escaped and a raw occurrence).
        Assert.Equal(Mask+" x",PrivacyCatalog.Text(escaped,overlap,false,budget:Left(2*escaped.Length)));
        Assert.Throws<InvalidDataException>(()=>PrivacyCatalog.Text(escaped,overlap,false,budget:Left(2*escaped.Length-1)));
    }
    [Fact]
    public void SpellingViewOwnsOnlyUnionOfSecretAndUrlIntervals()
    {
        // The secret starts in userinfo and ends in the hostname. The second URL has a
        // percent-encoded query name and an existing omission which the edit cannot consume.
        const string input=@"https:\/\/xy:pw@host.invalid\/a and \/p?s%76=demo<omitted: media>&q=ok";
        const string expected=@"https:\/\/<redacted>.invalid\/a and \/p?s%76=<redacted><omitted: media>&q=ok";
        string Edit(string value)=>PrivacyCatalog.ApplyEdits(value,PrivacyCatalog.EscapedSpellingEdits(value,["y:pw@host"],new()));
        Assert.Equal(expected,Edit(input));
        Assert.Equal(expected,Edit(expected));
    }
    [Fact]
    public void SpellingViewProtectsBoundariesAndRecognizesAllShortEscapes()
    {
        const string text=@"a\b\f\n\r\txyz b\q<redacted>z c\uD83D-next";
        string[] known=["\b\f\n\r\txyz",@"b\q<redacted>z",@"c\uD83D-next"];
        var edits=PrivacyCatalog.EscapedSpellingEdits(text,known,new());
        Assert.Equal(new PrivacyCatalog.SourceEdit(1,14,Mask),Assert.Single(edits));
        Assert.Equal(@"a<redacted> b\q<redacted>z c\uD83D-next",PrivacyCatalog.ApplyEdits(text,edits));
    }
    [Fact]
    public void SpellingViewSharesTheEnclosingTextBudget()
    {
        const string region=@" a\q\uD83D https:\/\q ";
        string text=string.Concat(Enumerable.Repeat(region,10_000));
        var budget=new PrivacyCatalog.Budget();
        budget.Text(PrivacyCatalog.MaxText-text.Length);
        int probes=0;
        void CheckWindow(int length) { Assert.InRange(length,1,12); probes++; }
        Assert.Empty(PrivacyCatalog.EscapedSpellingEdits(text,[Fable],budget,CheckWindow));
        Assert.Equal(40_000,probes);
        Assert.Throws<InvalidDataException>(()=>PrivacyCatalog.EscapedSpellingEdits(@"\q",[Fable],budget));
    }
    [Fact]
    public void SpellingAndSeparatorEditsShareTheSameBase()
    {
        const string value=@"FABLE\/123 log password=FABLE\/123 tail";
        var spellings=PrivacyCatalog.EscapedSpellingEdits(value,[Fable],new());
        int second=value.LastIndexOf("FABLE",StringComparison.Ordinal);
        PrivacyCatalog.SourceEdit[] separator=[new(second,value.Length,Mask)];
        var merged=PrivacyCatalog.MergeEdits(spellings,separator);
        const string expected=@"<redacted> log password=<redacted>";
        Assert.Equal(expected,PrivacyCatalog.ApplyEdits(value,merged));
        Assert.Equal(expected,WirePrivacy.ExportScrubString(value,[Fable],framed:false));
        Assert.Equal(expected,WirePrivacy.ExportScrubString(expected,[Fable],framed:false));
    }
    [Fact]
    public void EscapedSpellingsKeepDocumentSyntaxAndUnrelatedLexemes()
    {
        const string source="""{ "msg" : "xF\\u0041BLE\\/123y", "other" : "a\/b", "n" : 1.00 }""";
        const string expected="""{ "msg" : "x<redacted>y", "other" : "a\/b", "n" : 1.00 }""";
        string Export(string text)=>WirePrivacy.ExportScrubString(text,[Fable]);
        Assert.Equal(expected,Export(source));
        Assert.Equal(expected,Export(expected));
    }
    [Fact]
    public void EscapedSpellingsUseTheRegisteredBatchSnapshotWithoutChangingTheActivity()
    {
        KnownSecrets.Register(Fable);
        using var original=new Activity("sample").Start();
        const string text=@"before F\u0041BLE\/123 after";
        original.SetTag("note",text); original.Stop();
        var batch=new Batch<Activity>([original],1);
        var clean=Assert.Single(new AutoProcessor(Config()).PrepareExport(in batch,Resource.Empty).Spans);
        Assert.Equal("before "+Mask+" after",clean.GetTagItem("note"));
        Assert.Equal(text,original.GetTagItem("note"));
    }
    [Fact]
    public void EscapedRegisteredSecretInSpanNameKeyAndValueIsRedactedAtFinalExport()
    {
        // FABLE/123 is registered; FABLE/124 is not. Both are written with one layer of JSON escapes.
        KnownSecrets.Register(Fable);
        const string escaped=@"FABLE\/123", lookAlike=@"FABLE\/124";
        var processor=new AutoProcessor(Config());
        Activity Export(string name,IEnumerable<KeyValuePair<string,object?>> tags)
        {
            using var activity=new Activity(name).Start();
            foreach(var tag in tags) activity.SetTag(tag.Key,tag.Value);
            activity.Stop();
            var batch=new Batch<Activity>([activity],1);
            return Assert.Single(processor.PrepareExport(in batch,Resource.Empty).Spans);
        }
        var first=Export("run "+escaped,new Dictionary<string,object?> {
            ["note "+escaped]="keep", ["detail"]="before "+escaped+" after",
            ["also "+lookAlike]="keep", ["lookalike"]="see "+lookAlike+" here" });
        Assert.Equal("run "+Mask,first.DisplayName);
        Assert.Equal("run "+Mask,first.OperationName);
        Assert.Equal("keep",first.GetTagItem("note "+Mask));
        Assert.Null(first.GetTagItem("note "+escaped));
        Assert.Equal("before "+Mask+" after",first.GetTagItem("detail"));
        Assert.Equal("keep",first.GetTagItem("also "+lookAlike));
        Assert.Equal("see "+lookAlike+" here",first.GetTagItem("lookalike"));
        foreach(var tag in first.TagObjects)
        {
            Assert.DoesNotContain(escaped,tag.Key,StringComparison.Ordinal);
            if(tag.Value is string text) Assert.DoesNotContain(escaped,text,StringComparison.Ordinal);
        }
        // The exported result, exported again, is the same.
        var second=Export(first.DisplayName,first.TagObjects.ToArray());
        Assert.Equal(first.DisplayName,second.DisplayName);
        Assert.Equal(first.OperationName,second.OperationName);
        static KeyValuePair<string,object?>[] Sorted(Activity span)=>span.TagObjects.OrderBy(tag=>tag.Key,StringComparer.Ordinal).ToArray();
        Assert.Equal(Sorted(first),Sorted(second));
    }
    /// <summary>Every case input of the phase 1b, 1c, 1d and 1e r2 case files (spec/auto-instrumentation/notes) gives the case's
    /// expected text byte for byte (objects compared as the reference writes JSON, key order included). A later file's "changed"
    /// entry supersedes the expectation of the same-named earlier case.</summary>
    [Fact]
    public void EveryPairRuleNotesCasePassesByteForByte()
    {
        var expected=new Dictionary<string,(JsonNode Input,JsonNode? Expected)>(StringComparer.Ordinal); var order=new List<string>();
        foreach(string phase in new[] { "1b","1c","1d","1e-r2" })
        {
            var file=JsonNode.Parse(File.ReadAllText(Path.Combine(WireFixtureTests.Repo,"spec/auto-instrumentation/notes",$"pair-rule-{phase}-cases-1122.json")))!;
            foreach(var item in file["new_cases"]!.AsArray())
            {
                string name=item!["name"]!.GetValue<string>();
                var input=new JsonObject { ["site"]=item["site"]!.DeepClone(),["path"]=item["path"]!.DeepClone(),["value"]=item["value"]!.DeepClone() };
                if(!expected.ContainsKey(name)) order.Add(name);
                expected[name]=(input,item["expected"]?.DeepClone());
            }
            if(file["changed"] is JsonObject changed)
                foreach(var (name,item) in changed) expected[name]=(item!["input"]!.DeepClone(),item["expected"]?.DeepClone());
        }
        Assert.True(order.Count>=1393,$"{order.Count} cases");
        var failures=new List<string>();
        foreach(string name in order)
        {
            var (input,want)=expected[name];
            bool framed=input["site"]!.GetValue<string>()!="free_text_urls";
            JsonNode? actual=Actual(input["value"]!,input["path"]!.GetValue<string>(),null,[],framed);
            if(PrivacyText.Dumps(actual)!=PrivacyText.Dumps(want)) failures.Add(name+": expected "+PrivacyText.Dumps(want)+" actual "+PrivacyText.Dumps(actual));
        }
        Assert.True(failures.Count==0,$"{failures.Count}/{order.Count} failures\n"+string.Join('\n',failures.Take(30)));
    }
    [Theory]
    [InlineData("key")] [InlineData("passwd")] [InlineData("x-vault-token")]
    [InlineData("Set-Cookie.0")] [InlineData("nested.provider_credentials[0].value")]
    public void CredentialHarvestingRetainsPathsAndContainerAncestry(string key)
    {
        const string secret="S6_BODY_CREDENTIAL_9876";
        var body=new JsonObject { [key]=new JsonArray(new JsonObject { ["chunks"]=new JsonArray(secret) }) };
        var request=new RequestData { Body=Encoding.UTF8.GetBytes(body.ToJsonString()) };
        Assert.Contains(secret,WirePrivacy.RequestSecrets(request));
        Assert.Contains(secret,WirePrivacy.HeaderSecrets(new Dictionary<string,string> { [key]=secret }));
        Assert.Contains(secret,WirePrivacy.QuerySecrets("https://example.invalid/?"+Uri.EscapeDataString(key)+"="+secret));
    }
    [Fact]
    public void CredentialDiscoveryAndExportShareAllCatalogPatternsAndExclusions()
    {
        const string secret="S6_TRANSPORT_SECRET_9876";
        var catalog=JsonNode.Parse(File.ReadAllText(Shipping("privacy.json")))!;
        var names=catalog["credentials"]!["patterns"]!.AsArray().Select(n=>n!["example"]!.GetValue<string>())
            .Concat(catalog["credentials"]!["seed_names"]!.AsArray().Select(n=>n!.GetValue<string>()));
        foreach(string name in names)
        {
            Assert.True(WirePrivacy.CredentialKey(name),name);
            Assert.Contains(secret,WirePrivacy.HeaderSecrets(new Dictionary<string,string> { [name]=secret }));
            Assert.Contains(secret,WirePrivacy.QuerySecrets("https://example.invalid/?"+Uri.EscapeDataString(name)+"="+secret));
            Assert.Contains(secret,WirePrivacy.RequestSecrets(new RequestData { Body=Encoding.UTF8.GetBytes(new JsonObject { [name]=new JsonArray(secret) }.ToJsonString()) }));
        }
        foreach(var rule in catalog["credentials"]!["exclusions"]!.AsArray())
        foreach(string name in rule!["examples"]!.AsArray().Select(n=>n!.GetValue<string>()))
        {
            Assert.False(WirePrivacy.CredentialKey(name),name);
            Assert.Empty(WirePrivacy.HeaderSecrets(new Dictionary<string,string> { [name]=secret }));
            Assert.Empty(WirePrivacy.QuerySecrets("https://example.invalid/?"+Uri.EscapeDataString(name)+"="+secret));
            Assert.Empty(WirePrivacy.RequestSecrets(new RequestData { Body=Encoding.UTF8.GetBytes(new JsonObject { [name]=secret }.ToJsonString()) }));
        }
        // Catalog v3 removed the contextual logprob exemption. Generic request data
        // treats a logprob `token` like any other token field; only an explicit,
        // parsed provider response root may check logprob tokens by value instead.
        Assert.True(WirePrivacy.CredentialKey("choices.0.logprobs.content.0.token"));
        Assert.Contains("ordinary logprob text",WirePrivacy.RequestSecrets(new RequestData { Body="{\"choices\":[{\"logprobs\":{\"content\":[{\"token\":\"ordinary logprob text\"}]}}]}"u8.ToArray() }));
    }
    [Theory]
    [InlineData(false)] [InlineData(true)]
    public async Task AllActualOtlpSurfacesUseCatalogMediaCredentialsAndQueryContext(bool compatibility)
    {
        var tags=new ActivityTagsCollection {
            ["output.value"]="{\"mimeType\":\"audio/wav\",\"content\":\"QUJDREVG\",\"media_type\":\"audio/pcm\",\"value\":{\"chunk\":\"R0hJSktM\"}}",
            ["input.parts[0].content.chunk[0]"]="AQIDBA==",["input.parts[0].media_type[0]"]=new[] { "audio/pcm" },
            ["input.parts[1].content.chunk[0]"]="ordinary payload",["input.parts[0].transcript.content"]="spoken words",
            ["output.magic"]="iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB",["input.audio.0"]=new[] { 1,2,3 },
            ["http.response.url"]="https://example.invalid/?mime_type=audio%2Fpcm&content=AQIDBA%3D%3D&private-token=S6_URL_SECRET_9876&model=keep#anchor",
            ["opaque.uri"]="data:image/svg+xml,<svg title='S6_URI_PAYLOAD'>literal payload</svg>",
            ["provider.Set-Cookie[0]"]="S6_COOKIE_SECRET_9876",["ordinary.max_tokens"]=123 };
        await using var collector=new MockServer([],"application/json"); var privacy=new AutoProcessor(Config());
        using var exporter=new TrackingOtlpExporter(new OtlpExporterOptions { Endpoint=new Uri(collector.Url+"tracer/v1/traces"),Protocol=OtlpExportProtocol.HttpProtobuf },privacy,new ExportCompletion(),compatibility);
        using var source=new ActivitySource("OpenAI.S6",tags:tags);
        using var provider=Sdk.CreateTracerProviderBuilder().AddSource(source.Name)
            .SetResourceBuilder(ResourceBuilder.CreateEmpty().AddAttributes(tags.Select(p=>new KeyValuePair<string,object>(p.Key,p.Value!))))
            .AddProcessor(privacy).AddProcessor(new SimpleActivityExportProcessor(exporter)).Build();
        using var original=source.StartActivity("catalog",ActivityKind.Client,default(ActivityContext),links:new[] {
            new ActivityLink(new ActivityContext(ActivityTraceId.CreateRandom(),ActivitySpanId.CreateRandom(),ActivityTraceFlags.Recorded),tags) })!;
        foreach(var pair in tags) original.SetTag(pair.Key,pair.Value);
        original.SetStatus(ActivityStatusCode.Error,tags["output.value"] as string); original.AddEvent(new ActivityEvent("response",tags:tags)); original.Stop();
        string exported=Encoding.UTF8.GetString(Assert.Single(collector.Exports));
        foreach(string value in new[] { "QUJDREVG","R0hJSktM","AQIDBA","iVBORw0KGgo","S6_URL_SECRET_9876","S6_URI_PAYLOAD","S6_COOKIE_SECRET_9876" }) Assert.DoesNotContain(value,exported);
        Assert.Contains("spoken words",exported); Assert.Contains("ordinary payload",exported); Assert.Contains("model=keep#anchor",exported);
        Assert.Equal(123,original.GetTagItem("ordinary.max_tokens")); Assert.Equal("S6_COOKIE_SECRET_9876",original.GetTagItem("provider.Set-Cookie[0]"));
    }
    [Theory]
    [InlineData("net8.0")] [InlineData("net10.0")]
    public async Task RealHookHarvestsCatalogNamesAndCredentialArraysUnderCoveredCallsWithParity(string framework)
    {
        await using var server=new MockServer("{}"u8.ToArray(),"application/json");
        var environment=new Dictionary<string,string?> { ["FI_API_KEY"]="explicit-api-key",["FI_SECRET_KEY"]="explicit-secret-key",["FI_BASE_URL"]=server.Url };
        var baseline=await StartupHookTests.RunApp(server.Url+"v1/chat/completions","privacy_catalog_credentials",new(environment) { ["DOTNET_STARTUP_HOOKS"]=null },framework);
        var traced=await StartupHookTests.RunApp(server.Url+"v1/chat/completions","privacy_catalog_credentials",environment,framework);
        Assert.True(baseline.ExitCode==0,baseline.Error); Assert.True(traced.ExitCode==0,traced.Error);
        Assert.Equal("",baseline.Error); Assert.Equal("",traced.Error); Assert.Equal(baseline.Output,traced.Output);
        var bodies=server.RequestBodies.ToArray(); Assert.Equal(2,bodies.Length); Assert.Equal(bodies[0],bodies[1]);
        Assert.All(server.RequestHeaders,headers=>Assert.Equal("S6_HEADER_CREDENTIAL_9876",headers["x-vault-token"]));
        var spans=server.Exports.SelectMany(Otlp.Spans).ToArray(); Assert.Equal(2,spans.Length);
        Assert.DoesNotContain(spans,s=>s.Attributes.GetValueOrDefault("traceai.capture.layer") as string=="wire");
        foreach(var bytes in server.Exports)
        {
            string output=Encoding.UTF8.GetString(bytes);
            foreach(string secret in new[] { "S6_HEADER_CREDENTIAL_9876","S6_BODY_KEY_9876","S6_ARRAY_KEY_9876","S6_QUERY_CREDENTIAL_9876" }) Assert.DoesNotContain(secret,output);
        }
        Assert.Equal("<redacted> <redacted> <redacted> <redacted>",Assert.Single(spans,s=>s.Attributes.ContainsKey("later.echo")).Attributes["later.echo"]);
    }
}
