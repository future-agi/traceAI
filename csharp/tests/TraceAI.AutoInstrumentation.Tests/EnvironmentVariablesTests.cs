using System.Text.Json.Nodes;
using Xunit;

namespace TraceAI.AutoInstrumentation.Tests;

/// <summary>Which environment variables the agent reads as secrets when it starts, from the cases all agents share.</summary>
public class EnvironmentVariablesTests
{
    public static IEnumerable<object[]> Cases()
    {
        var cases=JsonNode.Parse(File.ReadAllText(Path.Combine(WireFixtureTests.Repo,"spec","auto-instrumentation","environment-variables.json")))!;
        foreach(var kind in new[] { "secret","not_secret" })
            foreach(var row in cases[kind]!.AsArray())
                // This agent does not read the vocabulary words (pwd, pass, pin, ...) in the name of a variable.
                if(row!["vocabulary"]==null) yield return new object[] { (string)row["name"]!,(string)row["value"]!,kind=="secret" };
    }
    [Theory]
    [MemberData(nameof(Cases))]
    public void OnlyTheValueOfASecretVariableIsReplaced(string name,string value,bool secret)=>
        Assert.Equal(secret,KnownSecrets.SecretVariable(name,value));
}
