using System.Net;

namespace FIInstrumentation.Tests;

/// <summary>Which redirects of a collector are followed, and to which address. The answers come from memory, nothing is sent.</summary>
public class CollectorRedirectsTests
{
    /// <summary>Answers the first request with a redirect and every other one with 200.</summary>
    private sealed class Collector(int status, string? location) : HttpMessageHandler
    {
        public readonly List<string> Asked = [];
        protected override HttpResponseMessage Send(HttpRequestMessage request, CancellationToken cancellationToken)
        {
            Assert.Equal(HttpMethod.Post, request.Method);
            Assert.Equal("key", Assert.Single(request.Headers.GetValues("x-api-key")));
            using var body = new MemoryStream();
            request.Content!.CopyTo(body, null, cancellationToken); // as a transport does, for each request
            Assert.Equal("batch"u8.ToArray(), body.ToArray());
            Asked.Add(request.RequestUri!.AbsoluteUri);
            var response = new HttpResponseMessage((HttpStatusCode)(Asked.Count == 1 ? status : 200));
            if (Asked.Count == 1 && location != null) response.Headers.TryAddWithoutValidation("Location", location);
            return response;
        }
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken) =>
            Task.FromResult(Send(request, cancellationToken));
    }

    private static async Task<(int Status, List<string> Asked)> Post(string from, int status, string? location, bool async)
    {
        var collector = new Collector(status, location);
        using var client = new HttpClient(new CollectorRedirects(collector));
        using var request = new HttpRequestMessage(HttpMethod.Post, from) { Content = new ByteArrayContent("batch"u8.ToArray()) };
        request.Headers.Add("x-api-key", "key");
        using var response = async ? await client.SendAsync(request) : client.Send(request);
        return ((int)response.StatusCode, collector.Asked);
    }

    [Theory]
    [InlineData("http://collector.example/v1/traces", "http://collector.example:4318/v1/traces", "http://collector.example:4318/v1/traces")]
    [InlineData("http://collector.example/v1/traces", "https://COLLECTOR.example/v1/traces/", "https://collector.example/v1/traces/")]
    [InlineData("https://collector.example:8443/v1/traces", "https://collector.example/v1/traces", "https://collector.example/v1/traces")]
    [InlineData("https://collector.example/v1/traces", "/v1/traces/", "https://collector.example/v1/traces/")]
    [InlineData("https://collector.example/v1/traces", "?tenant=a%20b", "https://collector.example/v1/traces?tenant=a%20b")]
    [InlineData("https://collector.example/v1/traces", "//collector.example:9443/a%2Fb", "https://collector.example:9443/a%2Fb")]
    [InlineData("https://collector.example/v1/traces", "https://user:word@collector.example/moved", "https://collector.example/moved")]
    [InlineData("http://[::1]:4318/v1/traces", "http://[::1]:4319/v1/traces", "http://[::1]:4319/v1/traces")]
    public async Task ARedirectOnTheSameHostIsFollowed(string from, string location, string to)
    {
        foreach (var status in new[] { 307, 308 })
            foreach (var async in new[] { false, true })
            {
                var (answer, asked) = await Post(from, status, location, async);
                Assert.Equal(200, answer);
                Assert.Equal([from, to], asked);
            }
    }

    [Theory]
    [InlineData(307, "https://other.example/v1/traces")]
    [InlineData(308, "https://collector.example.other.example/v1/traces")]
    [InlineData(307, "//other.example/v1/traces")]
    [InlineData(307, "https://collector.example@other.example/v1/traces")]
    [InlineData(307, "https://other.example\\@collector.example/v1/traces")]
    [InlineData(307, "http://collector.example/v1/traces")]
    [InlineData(308, "ftp://collector.example/v1/traces")]
    [InlineData(307, "https://")]
    [InlineData(307, "")]
    [InlineData(307, null)]
    [InlineData(300, "https://collector.example/moved")]
    [InlineData(301, "https://collector.example/moved")]
    [InlineData(302, "https://collector.example/moved")]
    [InlineData(303, "https://collector.example/moved")]
    [InlineData(304, null)]
    public async Task AnyOtherRedirectIsAFailedExport(int status, string? location)
    {
        foreach (var async in new[] { false, true })
        {
            var (answer, asked) = await Post("https://collector.example/v1/traces", status, location, async);
            Assert.Equal(status, answer);
            Assert.Equal(["https://collector.example/v1/traces"], asked);
        }
    }

    [Theory]
    [InlineData(200)]
    [InlineData(401)]
    [InlineData(503)]
    public async Task OtherAnswersStayAsTheyAre(int status)
    {
        var (answer, asked) = await Post("https://collector.example/v1/traces", status, "https://collector.example/moved", async: false);
        Assert.Equal(status, answer);
        Assert.Single(asked);
    }
}
