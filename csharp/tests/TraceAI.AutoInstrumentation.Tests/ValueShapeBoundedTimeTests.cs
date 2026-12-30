using System.Diagnostics;
using System.Text;
using System.Text.RegularExpressions;
using TraceAI.AutoInstrumentation.Wire;
using Xunit;
using Xunit.Abstractions;

namespace TraceAI.AutoInstrumentation.Tests;

/// <summary>Every known credential shape must be read in bounded time on adversarial repeated-start input (no quadratic reads), a real JWT
/// must be replaced whole, and the hand-written reader must find what the shapes say when they are written as regular expressions.
/// Entry point: WirePrivacy.ScrubString. Note ScrubString turns an exception into the placeholder, so a wrong read shows up here
/// as a wrong text.</summary>
public class ValueShapeBoundedTimeTests(ITestOutputHelper output)
{
    private const int Repeats=10_000;
    private const double BudgetMs=100;
    private static string Rep(string unit,int n=Repeats,string tail="")=>new StringBuilder(unit.Length*n+tail.Length).Insert(0,unit,n).Append(tail).ToString();
    private static string Scrub(string value)=>WirePrivacy.ScrubString(value);
    private void Bounded(string name,string input)
    {
        Scrub(Rep("warm-up ",16)+"eyJ-"); // warm up the JIT and the static catalog
        double ms=double.MaxValue;
        for(int run=0;run<3;run++){ var clock=Stopwatch.StartNew(); Scrub(input); clock.Stop(); ms=Math.Min(ms,clock.Elapsed.TotalMilliseconds); } // the fastest of three, so one slow run does not decide
        output.WriteLine($"{name}: {input.Length} chars, {ms:F1} ms (budget {BudgetMs} ms)");
        Assert.True(ms<BudgetMs,$"{name}: {input.Length} chars took {ms:F1} ms, budget {BudgetMs} ms");
    }
    [Fact] public void JwtDotFreeRepeatedStartIsBounded()=>Bounded("jwt eyJ-*N",Rep("eyJ-"));
    [Fact] public void JwtRepeatedStartEndingInDotIsBounded()=>Bounded("jwt eyJ-*N+.",Rep("eyJ-",Repeats,"."));
    [Fact] public void JwtTwoDotRepeatedStartIsBounded()=>Bounded("jwt (eyJ.eyJ-)*5000",Rep("eyJ.eyJ-",5_000));
    [Fact] public void JwtTwoSegmentRepeatedStartIsBounded()=>Bounded("jwt (eyJaaaaaaaa.)*N",Rep("eyJaaaaaaaa.",Repeats));
    [Fact] public void ProviderKeyRepeatedStartIsBounded()=>Bounded("sk-*N",Rep("sk-"));
    [Fact] public void AwsAccessKeyAkiaRepeatedStartIsBounded()=>Bounded("AKIA*N",Rep("AKIA"));
    [Fact] public void AwsAccessKeyAsiaRepeatedStartIsBounded()=>Bounded("ASIA*N",Rep("ASIA"));
    [Fact] public void AuthorizationBearerRepeatedStartIsBounded()=>Bounded("Bearer *N",Rep("Bearer "));
    [Fact] public void AuthorizationBasicRepeatedStartIsBounded()=>Bounded("Basic *N",Rep("Basic "));
    [Fact] public void PrivateKeyPemRepeatedStartIsBounded()=>Bounded("BEGIN PRIVATE KEY*N",Rep("-----BEGIN PRIVATE KEY-----"));
    [Fact] public void PrivateKeyPemRepeatedStartWithQualifierIsBounded()=>Bounded("BEGIN RSA PRIVATE KEY*N",Rep("-----BEGIN RSA PRIVATE KEY-----\n"));

    private const string Header="eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9", Payload="eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkphbmUgRG9lIiwiaWF0IjoxNTE2MjM5MDIyfQ";
    private static readonly string Redacted=PrivacyCatalog.Redacted;
    public static TheoryData<string,string,string> Jwts()
    {
        string sig="SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c", dashSig="SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQss-", underSig="abcDEF123_-xyz987654321_";
        string jwt=$"{Header}.{Payload}.{sig}";
        return new()
        {
            { "plain",jwt,Redacted },
            { "signature ends in dash",$"{Header}.{Payload}.{dashSig}",Redacted },
            { "signature ends in underscore",$"{Header}.{Payload}.{underSig}_",Redacted },
            { "preceded by dash",$"x-{jwt}","x-"+Redacted },
            { "preceded by underscore-free word dash",$"access-token-{Header}.{Payload}.{dashSig}","access-token-"+Redacted },
            { "in surrounding text",$"note: {jwt}, expires soon.",$"note: {Redacted}, expires soon." },
            { "in surrounding text after a credential name",$"token: {jwt}, expires soon.",$"token: {Redacted}, expires soon." },
            { "in surrounding text, dash-ending signature",$"got {Header}.{Payload}.{dashSig} here",$"got {Redacted} here" },
            { "quoted in JSON-ish text",$"{{\"id_token\":\"{Header}.{Payload}.{dashSig}\"}}","{\"id_token\":\""+Redacted+"\"}" },
        };
    }
    [Theory,MemberData(nameof(Jwts))]
    public void RealJwtIsReplacedWhole(string name,string input,string expected)
    {
        string actual=Scrub(input);
        Assert.True(expected==actual,$"{name}: expected '{expected}' but got '{actual}'");
        Assert.DoesNotContain("eyJ",actual); Assert.DoesNotContain(Payload,actual);
    }

    // ---- Large real tokens: the jwt shape must be unbounded, so a big header or payload is replaced whole. ----
    private static string B64(int n){ var sb=new StringBuilder(n); const string a="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"; for(int i=0;i<n;i++) sb.Append(a[(i*7+i/13)%a.Length]); return sb.ToString(); }
    public static TheoryData<string,string> LargeJwts()
    {
        string sig="SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c";
        string bigHeader="eyJ"+B64(2048), bigPayload="eyJ"+B64(12*1024);
        string a=$"{bigHeader}.{Payload}.{sig}", b=$"{Header}.{bigPayload}.{sig}";
        return new() { { "2KB header",a }, { "12KB payload",b }, { "Bearer + 2KB header","Bearer "+a }, { "Bearer + 12KB payload","Bearer "+b } };
    }
    [Theory,MemberData(nameof(LargeJwts))]
    public void LargeJwtIsReplacedWhole(string name,string input)
    {
        // The scheme word belongs to the value: "Bearer <token>" is one placeholder.
        string actual=Scrub(input);
        Assert.True(Redacted==actual,$"{name}: expected whole redaction but got {actual.Length} chars: '{(actual.Length>80?actual[..80]:actual)}...'");
    }

    // ---- Differential: the hand-written reader against the shapes as regular expressions (the table of the shared rule). -----------
    private const string S=PrivacyText.SpaceClass+@"\ufeff", K="[A-Za-z0-9_-]", B="(?<![A-Za-z0-9_])";
    private const string Mix="(?="+K+"{0,79}[A-Z])(?="+K+"{0,79}[a-z])(?="+K+"{0,77}[A-Za-z][0-9][A-Za-z])";
    private static Regex Rx(string pattern,bool ignoreCase=false)=>new(pattern,RegexOptions.CultureInvariant|(ignoreCase?RegexOptions.IgnoreCase:RegexOptions.None));
    private static readonly Regex[] Shapes=[
        Rx(B+"sk-"+K+"{20,}"), Rx(B+"(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9_])"), Rx(B+"eyJ"+K+@"{8,}\."+K+@"{8,}\."+K+"{8,}"),
        Rx(B+"(?:Bearer|Basic)["+S+"]+[A-Za-z0-9+/_=-]{8,}",true), Rx(B+@"Bearer[ \t]+(?=[A-Za-z0-9._~+/=-]*[0-9])[A-Za-z0-9._~+/=-]{16,}",true),
        Rx(@"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----[\s\S]*?(?:-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|\z)"),
        Rx(@"-----BEGIN [A-Z ]{0,32}PRIVATE KEY(?: BLOCK)?-----(?=["+S+@"\\nr]*(?:[A-Za-z-]+: [^\r\n]*["+S+@"\\nr]+)*[A-Za-z0-9+/]{16,})(?:(?!-----END )[\s\S])*(?:-----END [A-Z ]{0,32}PRIVATE KEY(?: BLOCK)?-----)?"),
        Rx(B+"(?:sk|pk|rk)[-_](?:live|test|prod)[-_][A-Za-z0-9]{20,}"), Rx(B+"gh[pousr]_[A-Za-z0-9]{36,}"), Rx(B+"github_pat_[A-Za-z0-9_]{20,}"),
        Rx(B+"xox[abprs]-[A-Za-z0-9-]{10,}"), Rx(B+"AIza[0-9A-Za-z_-]{35}"), Rx(B+"glpat-"+K+"{20,}"),
        Rx(B+"(?:gsk_"+Mix+"[A-Za-z0-9]{52}|xai-"+Mix+K+"{80}|r8_"+Mix+K+"{37}|tgp_v1_"+Mix+K+"{43}|(?<![/.-])pa-"+Mix+K+"{43}"
            +"|hf_(?=[A-Za-z0-9]{0,32}[A-Z]{2})(?=[A-Za-z0-9]{0,33}[a-z])[A-Za-z0-9]{34}"
            +"|fw_(?=[A-Za-z]{0,23}[0-9])(?=[A-Z0-9]{0,23}[a-z])(?=[A-Za-z0-9]{0,22}(?:[A-Z]{2}|[0-9][a-z]))(?=[a-z0-9]{0,23}[A-Z])(?:[A-Za-z0-9]{24}|[A-Za-z0-9]{22})"
            +"|(?:csk-|pplx-)(?=[A-Z0-9]{0,59}[a-z])(?=[A-Za-z]{0,59}[0-9])[A-Za-z0-9]{48,60})(?!"+K+")")];
    /// <summary>Which characters of input stand in a shape.</summary>
    private static bool[] Covered(int length,IEnumerable<(int Start,int End)> spans)
    {
        var covered=new bool[length];
        foreach(var (start,end) in spans) for(int i=start;i<end;i++) covered[i]=true;
        return covered;
    }
    private static bool Same(string input,string label)
    {
        var expected=Covered(input.Length,Shapes.SelectMany(shape=>shape.Matches(input)).Select(match=>(match.Index,match.Index+match.Length)));
        var actual=Covered(input.Length,CredentialRule.Shapes(input));
        string Show(bool[] covered)=>string.Concat(input.Select((c,i)=>covered[i]?'#':c));
        Assert.True(expected.SequenceEqual(actual),$"{label}: input '{input}'\nexpected '{Show(expected)}'\nactual   '{Show(actual)}'");
        return expected.Contains(true);
    }
    [Fact] public void TheReaderFindsTheShapesOfRandomTexts()
    {
        string mixed="aB1cD2eF3gH4iJ5kL6mN7oP8qR9sT0uV1wX2yZ3aB4cD5eF6gH7iJ8kL9mN0oP1qR2sT3uV4wX5yZ6aB7cD8eF9gH0iJ1kL2mN3oP4";
        string[] starts=["sk-","AKIA","ASIA","eyJ","Bearer ","bEARER\u00a0","Basic ","sk_live_","pk-test-","rk_prod_","ghp_","gho_","github_pat_","xoxb-","AIza","glpat-","gsk_","xai-","r8_","tgp_v1_","pa-","hf_","fw_","csk-","pplx-",
            "-----BEGIN PRIVATE KEY-----","-----BEGIN RSA PRIVATE KEY-----\n","-----BEGIN DSA PRIVATE KEY-----\n","-----BEGIN PGP PRIVATE KEY BLOCK-----\nVersion: 1 x\n\n","-----END PRIVATE KEY-----","-----END RSA PRIVATE KEY-----","-----END DSA PRIVATE KEY-----"];
        int[] lengths=[0,3,8,10,16,20,22,23,24,34,35,36,37,43,48,52,60,61,80];
        string[] joints=[" ",".","-","_","","\n","/","\u00e9","\u0301","=","\"","\\n","~"];
        var random=new Random(20260101); int hits=0; const int Rounds=30_000;
        for(int round=0;round<Rounds;round++)
        {
            var text=new StringBuilder();
            for(int n=random.Next(1,6);n>0;n--)
            {
                if(random.Next(4)>0) text.Append(starts[random.Next(starts.Length)]);
                int length=lengths[random.Next(lengths.Length)],from=random.Next(mixed.Length-80);
                string value=mixed.Substring(from,length);
                text.Append(random.Next(6) switch { 0=>value.ToUpperInvariant(),1=>value.ToLowerInvariant(),2=>new string('a',length),_=>value }).Append(joints[random.Next(joints.Length)]);
            }
            if(Same(text.ToString(),$"round {round}")) hits++;
        }
        output.WriteLine($"{Rounds} random texts, {hits} with a shape");
        Assert.True(hits>5000,$"only {hits} texts hold a shape");
    }
    [Fact] public void AJwtThatIsBrokenAtAnyPositionIsReadAsTheShapeSays()
    {
        string run=$"{Header}.{Payload}.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c";
        foreach(var (before,after) in new[]{ ("",""),("Bearer ",""),("x-"," tail"),("\u00e9","."),("a.","-eyJ") })
            for(int k=0;k<run.Length;k++)
            {
                foreach(string replacement in new[]{ " ","!","\u00e9","\n" }) Same(before+run[..k]+replacement+run[(k+1)..]+after,$"replaced at {k}");
                Same(before+run.Remove(k,1)+after,$"removed at {k}");
                foreach(string added in new[]{ ".","eyJ","-" }) Same(before+run.Insert(k,added)+after,$"{added} added at {k}");
            }
    }
    // A shape starts after every character that is no ASCII letter, digit or '_': also right after an accented letter, a letter of another
    // script, a combining mark or a joiner.
    [Theory]
    [InlineData("\u00e9")] [InlineData("\u00c9")] [InlineData("\u0301")] [InlineData("\u200c")] [InlineData("\u200d")] [InlineData("\u4e2d")] [InlineData("\u0663")]
    [InlineData("\u203f")] [InlineData("\ud83d\ude00")] [InlineData("\u00a0")] [InlineData("\u2013")] [InlineData("\u00b2")]
    public void AJwtNextToAnotherCharacterIsReplaced(string next)
    {
        const string jwt=Header+"."+Payload+".SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c";
        Assert.Equal(next+"<redacted>"+next+" "+next+"<redacted>",WirePrivacy.ScrubString(next+jwt+next+" "+next+jwt,null,"",null,false));
        Assert.Equal("a"+jwt,WirePrivacy.ScrubString("a"+jwt,null,"",null,false));
    }
    // 4 MiB, the text budget.
    [Fact] public void ShapesOfOneLargeTextAreTheShapesOfItsParts()
    {
        string unit=$"{Header}.{Payload}.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c";
        var sb=new StringBuilder(); var rng=new Random(5);
        while(sb.Length<4*1024*1024-4096)
        {
            sb.Append(rng.Next(6) switch { 0=>unit, 1=>"eyJ-eyJ.", 2=>"Bearer "+unit, 3=>"eyJ"+B64(rng.Next(3000)), 4=>"."+B64(rng.Next(40)), _=>" x\u00e9 " });
        }
        string input=sb.ToString();
        var clock=Stopwatch.StartNew(); var found=CredentialRule.Shapes(input); clock.Stop();
        output.WriteLine($"large input: {input.Length} chars, {found.Count} shapes, {clock.ElapsedMilliseconds} ms");
        var expected=Covered(input.Length,Shapes.Take(5).SelectMany(shape=>shape.Matches(input)).Select(match=>(match.Index,match.Index+match.Length)));
        Assert.True(expected.SequenceEqual(Covered(input.Length,found)),"large input differs from the shapes");
    }
}
