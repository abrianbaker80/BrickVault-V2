using System.Net;
using System.Net.Http.Headers;

namespace BrickVault.Api;

internal sealed class SimulatedStoreClient : IDisposable
{
    private readonly HttpClient client;

    internal SimulatedStoreClient(int port)
    {
        if (port is < 1 or > 65535) throw new ArgumentOutOfRangeException(nameof(port));
        client = new HttpClient(new SocketsHttpHandler
        {
            AllowAutoRedirect = false, UseProxy = false, UseCookies = false,
            Credentials = null, ActivityHeadersPropagator = null
        })
        {
            BaseAddress = new Uri($"http://127.0.0.1:{port}/api/store/v1/"),
            MaxResponseContentBufferSize = 4 * 1024 * 1024,
            Timeout = TimeSpan.FromSeconds(10)
        };
        client.DefaultRequestHeaders.Accept.Add(new MediaTypeWithQualityHeaderValue("application/json"));
    }

    public void Dispose() => client.Dispose();

    internal async Task<(byte[]? Bytes, string? Failure)> Read(string path, CancellationToken token)
    {
        try
        {
            using var response = await client.GetAsync(path, token);
            if (response.StatusCode != HttpStatusCode.OK) return (null, "http-error");
            if (!string.Equals(response.Content.Headers.ContentType?.MediaType, "application/json", StringComparison.OrdinalIgnoreCase))
                return (null, "invalid-response");
            return (await response.Content.ReadAsByteArrayAsync(token), null);
        }
        catch (HttpRequestException) { return (null, "unavailable"); }
        catch (OperationCanceledException) when (!token.IsCancellationRequested) { return (null, "unavailable"); }
    }
}
