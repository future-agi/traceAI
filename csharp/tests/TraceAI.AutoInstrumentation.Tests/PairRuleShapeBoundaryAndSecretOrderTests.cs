using TraceAI.AutoInstrumentation.Wire;
using Xunit;

namespace TraceAI.AutoInstrumentation.Tests;

/// <summary>Value-shape word boundaries as the spec's reference reads them (Python's word characters), known secrets applied one
/// at a time before the pair rule, and JSON text that holds more than one value. Each expected text is the reference's output
/// (Reference.scrub in spec/auto-instrumentation/generate_privacy_fixtures.py) for the same input, or more redacted where noted.</summary>
public class PairRuleShapeBoundaryAndSecretOrderTests
{
    // A combining mark, a zero-width non-joiner, a zero-width joiner and connector punctuation are no word characters for the
    // reference, so each shape next to one of them starts or ends at a word boundary and is replaced.
    public static TheoryData<string,string,bool,string> ShapeNextToNonWordCharacters=>new()
    {
        { "\u0301sk-SYNTHETICabcdefghij0123", "input.value", true, "\u0301<redacted>" },
        { "note \u0301sk-SYNTHETICabcdefghij0123\u0301 end", "input.value", true, "note \u0301<redacted>\u0301 end" },
        { "\u0301sk-SYNTHETICabcdefghij0123", "", false, "\u0301<redacted>" },
        { "note \u0301sk-SYNTHETICabcdefghij0123\u0301 end", "", false, "note \u0301<redacted>\u0301 end" },
        { "\u200Csk-SYNTHETICabcdefghij0123", "input.value", true, "\u200C<redacted>" },
        { "note \u200Csk-SYNTHETICabcdefghij0123\u200C end", "input.value", true, "note \u200C<redacted>\u200C end" },
        { "\u200Csk-SYNTHETICabcdefghij0123", "", false, "\u200C<redacted>" },
        { "note \u200Csk-SYNTHETICabcdefghij0123\u200C end", "", false, "note \u200C<redacted>\u200C end" },
        { "\u200Dsk-SYNTHETICabcdefghij0123", "input.value", true, "\u200D<redacted>" },
        { "note \u200Dsk-SYNTHETICabcdefghij0123\u200D end", "input.value", true, "note \u200D<redacted>\u200D end" },
        { "\u200Dsk-SYNTHETICabcdefghij0123", "", false, "\u200D<redacted>" },
        { "note \u200Dsk-SYNTHETICabcdefghij0123\u200D end", "", false, "note \u200D<redacted>\u200D end" },
        { "\u203Fsk-SYNTHETICabcdefghij0123", "input.value", true, "\u203F<redacted>" },
        { "note \u203Fsk-SYNTHETICabcdefghij0123\u203F end", "input.value", true, "note \u203F<redacted>\u203F end" },
        { "\u203Fsk-SYNTHETICabcdefghij0123", "", false, "\u203F<redacted>" },
        { "note \u203Fsk-SYNTHETICabcdefghij0123\u203F end", "", false, "note \u203F<redacted>\u203F end" },
        { "\u0301AKIASYNTHETIC0123ABC", "input.value", true, "\u0301<redacted>" },
        { "note \u0301AKIASYNTHETIC0123ABC\u0301 end", "input.value", true, "note \u0301<redacted>\u0301 end" },
        { "\u0301AKIASYNTHETIC0123ABC", "", false, "\u0301<redacted>" },
        { "note \u0301AKIASYNTHETIC0123ABC\u0301 end", "", false, "note \u0301<redacted>\u0301 end" },
        { "\u200CAKIASYNTHETIC0123ABC", "input.value", true, "\u200C<redacted>" },
        { "note \u200CAKIASYNTHETIC0123ABC\u200C end", "input.value", true, "note \u200C<redacted>\u200C end" },
        { "\u200CAKIASYNTHETIC0123ABC", "", false, "\u200C<redacted>" },
        { "note \u200CAKIASYNTHETIC0123ABC\u200C end", "", false, "note \u200C<redacted>\u200C end" },
        { "\u200DAKIASYNTHETIC0123ABC", "input.value", true, "\u200D<redacted>" },
        { "note \u200DAKIASYNTHETIC0123ABC\u200D end", "input.value", true, "note \u200D<redacted>\u200D end" },
        { "\u200DAKIASYNTHETIC0123ABC", "", false, "\u200D<redacted>" },
        { "note \u200DAKIASYNTHETIC0123ABC\u200D end", "", false, "note \u200D<redacted>\u200D end" },
        { "\u203FAKIASYNTHETIC0123ABC", "input.value", true, "\u203F<redacted>" },
        { "note \u203FAKIASYNTHETIC0123ABC\u203F end", "input.value", true, "note \u203F<redacted>\u203F end" },
        { "\u203FAKIASYNTHETIC0123ABC", "", false, "\u203F<redacted>" },
        { "note \u203FAKIASYNTHETIC0123ABC\u203F end", "", false, "note \u203F<redacted>\u203F end" },
        { "\u0301Bearer SYNTHETICabc123", "input.value", true, "\u0301<redacted>" },
        { "note \u0301Bearer SYNTHETICabc123\u0301 end", "input.value", true, "note \u0301<redacted>\u0301 end" },
        { "\u0301Bearer SYNTHETICabc123", "", false, "\u0301<redacted>" },
        { "note \u0301Bearer SYNTHETICabc123\u0301 end", "", false, "note \u0301<redacted>\u0301 end" },
        { "\u200CBearer SYNTHETICabc123", "input.value", true, "\u200C<redacted>" },
        { "note \u200CBearer SYNTHETICabc123\u200C end", "input.value", true, "note \u200C<redacted>\u200C end" },
        { "\u200CBearer SYNTHETICabc123", "", false, "\u200C<redacted>" },
        { "note \u200CBearer SYNTHETICabc123\u200C end", "", false, "note \u200C<redacted>\u200C end" },
        { "\u200DBearer SYNTHETICabc123", "input.value", true, "\u200D<redacted>" },
        { "note \u200DBearer SYNTHETICabc123\u200D end", "input.value", true, "note \u200D<redacted>\u200D end" },
        { "\u200DBearer SYNTHETICabc123", "", false, "\u200D<redacted>" },
        { "note \u200DBearer SYNTHETICabc123\u200D end", "", false, "note \u200D<redacted>\u200D end" },
        { "\u203FBearer SYNTHETICabc123", "input.value", true, "\u203F<redacted>" },
        { "note \u203FBearer SYNTHETICabc123\u203F end", "input.value", true, "note \u203F<redacted>\u203F end" },
        { "\u203FBearer SYNTHETICabc123", "", false, "\u203F<redacted>" },
        { "note \u203FBearer SYNTHETICabc123\u203F end", "", false, "note \u203F<redacted>\u203F end" },
        { "\u0301eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJlMTIz", "input.value", true, "\u0301<redacted>" },
        { "note \u0301eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJlMTIz\u0301 end", "input.value", true, "note \u0301<redacted>\u0301 end" },
        { "\u0301eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJlMTIz", "", false, "\u0301<redacted>" },
        { "note \u0301eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJlMTIz\u0301 end", "", false, "note \u0301<redacted>\u0301 end" },
        { "\u200CeyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJlMTIz", "input.value", true, "\u200C<redacted>" },
        { "note \u200CeyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJlMTIz\u200C end", "input.value", true, "note \u200C<redacted>\u200C end" },
        { "\u200CeyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJlMTIz", "", false, "\u200C<redacted>" },
        { "note \u200CeyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJlMTIz\u200C end", "", false, "note \u200C<redacted>\u200C end" },
        { "\u200DeyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJlMTIz", "input.value", true, "\u200D<redacted>" },
        { "note \u200DeyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJlMTIz\u200D end", "input.value", true, "note \u200D<redacted>\u200D end" },
        { "\u200DeyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJlMTIz", "", false, "\u200D<redacted>" },
        { "note \u200DeyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJlMTIz\u200D end", "", false, "note \u200D<redacted>\u200D end" },
        { "\u203FeyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJlMTIz", "input.value", true, "\u203F<redacted>" },
        { "note \u203FeyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJlMTIz\u203F end", "input.value", true, "note \u203F<redacted>\u203F end" },
        { "\u203FeyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJlMTIz", "", false, "\u203F<redacted>" },
        { "note \u203FeyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJlMTIz\u203F end", "", false, "note \u203F<redacted>\u203F end" },
    };
    [Theory, MemberData(nameof(ShapeNextToNonWordCharacters))]
    public void AValueShapeNextToACombiningMarkJoinerOrConnectorIsReplacedAsTheReferenceReplacesIt(string value,string path,bool framed,string expected)
        =>Assert.Equal(expected,WirePrivacy.ScrubString(value,null,path,null,framed));

    // Known secrets and the credential rule read the same unchanged text, so a credential name that a known secret overlaps is still
    // read and its value is replaced. Each run of overlapping occurrences is ONE placeholder (no secret character survives); a value
    // that only touches it is a second one.
    public static TheoryData<string,string[],string> OverlappingSecretsBeforeAPair=>new()
    {
        { "D1XDZ11Bauth=TAILV7Xk2LmP9vRt4WzB", ["XDZ11Bau","D1XDZ11B"], "<redacted>th=<redacted>" },
        { "note YXXBDC1-api_key: fooTAILV43, end", ["api_key:","YXXBDC1-ap"], "note <redacted> <redacted>, end" },
        { "DZ-B-0-api_key=\"TAILV393", ["pi_key=\"","DZ-B-0-api_"], "<redacted><redacted>" },
    };
    [Theory, MemberData(nameof(OverlappingSecretsBeforeAPair))]
    public void OverlappingKnownSecretsLeaveTheCredentialPairReadable(string value,string[] secrets,string expected)
    {
        foreach(var (path,framed) in new[]{ ("",false),("input.value",true) })
        {
            string actual=WirePrivacy.ScrubString(value,secrets,path,null,framed);
            Assert.Equal(expected,actual);
            Assert.DoesNotContain("TAILV",actual);
            Assert.Equal(actual,WirePrivacy.ScrubString(actual,secrets,path,null,framed));
        }
    }

    // A JSON value followed by more text is no JSON text: the credential rule reads the whole string, the text around the credential
    // stays, and no marker is left at any site.
    [Theory]
    [InlineData("{} password=TAILV tail","{} password=<redacted> tail")]
    [InlineData("[1] token: TAILV7Xk2LmP9vRt4WzB","[1] token: <redacted>")]
    [InlineData("{\"a\":1} trailing password=TAILV","{\"a\":1} trailing password=<redacted>")]
    [InlineData("{\"a\":\"x\"} password=TAILV","{\"a\":\"x\"} password=<redacted>")]
    public void JsonFollowedByTextKeepsNoMarker(string value,string expected)
    {
        Assert.Equal(expected,WirePrivacy.ScrubString(value,null,"input.value"));
        foreach(var path in new[]{ "","input.value","http.request.body","gen_ai.prompt" })
            foreach(var framed in new[]{ true,false })
                Assert.DoesNotContain("TAILV",WirePrivacy.ScrubString(value,null,path,null,framed));
        Assert.DoesNotContain("TAILV",WirePrivacy.ScrubString("{\"m\":"+System.Text.Json.JsonSerializer.Serialize(value)+"}",null,"input.value"));
    }
}
