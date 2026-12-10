using System.Net;
using System.Net.Http.Headers;
using System.Text.Json;

namespace BrickVault.Api;

internal sealed class SimulatedStoreClient : IDisposable
{
    private readonly HttpClient client;
    private readonly MarketplaceAdmission admission;

    internal SimulatedStoreClient(int port, MarketplaceAdmission admission)
    {
        if (port is < 1 or > 65535) throw new ArgumentOutOfRangeException(nameof(port));
        this.admission = admission;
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

    internal async Task<(byte[]? Bytes, string? Failure)> Read(string path, MarketplaceCallKind kind, CancellationToken token,
        Guid? requiredStore = null)
    {
        var result = await Send(HttpMethod.Get, path, null, kind, token, requiredStore);
        return result.StatusCode == 200 && result.Failure is null ? (result.Bytes, null) : (null, result.Failure ?? "http-error");
    }

    internal Task<MarketplaceHttpResult> Send(HttpMethod method, string path, byte[]? body, MarketplaceCallKind kind, CancellationToken token,
        Guid? requiredStore = null, string? orderToken = null)
    {
        if (path.Length == 0 || path[0] == '/' || path.Contains('\\') || path.Contains('#') ||
            !Uri.TryCreate(client.BaseAddress, path, out var target) || !client.BaseAddress!.IsBaseOf(target) ||
            target.UserInfo.Length != 0)
            throw new ArgumentException("Expected a fixed simulator store path.", nameof(path));
        return admission.Call(kind, method == HttpMethod.Get, ct => Dispatch(method, target, body, requiredStore, orderToken, ct), token);
    }

    private async Task<MarketplaceHttpResult> Dispatch(HttpMethod method, Uri target, byte[]? body, Guid? requiredStore, string? orderToken, CancellationToken token)
    {
        try
        {
            using var request = new HttpRequestMessage(method, target);
            if (requiredStore is { } id) request.Headers.Add("X-BV-Simulator-Id", id.ToString("D"));
            if (orderToken is not null) request.Headers.IfMatch.Add(new EntityTagHeaderValue("\"" + orderToken + "\""));
            if (body is not null)
            {
                request.Content = new ByteArrayContent(body);
                if (body.Length>0) request.Content.Headers.ContentType = new MediaTypeHeaderValue("application/json");
            }
            using var response = await client.SendAsync(request, token);
            var status = (int)response.StatusCode;
            if (status is < 100 or > 599) return new(true, null, null, "invalid-response");
            var retry = response.Headers.RetryAfter?.Delta ?? (response.Headers.RetryAfter?.Date - DateTimeOffset.UtcNow);
            var json = string.Equals(response.Content.Headers.ContentType?.MediaType, "application/json", StringComparison.OrdinalIgnoreCase);
            var bytes = json ? await response.Content.ReadAsByteArrayAsync(token) : null;
            var (meta, store) = ResponseIdentity(bytes);
            var failure = (response.StatusCode, meta) switch
            {
                (HttpStatusCode.TooManyRequests, _) or (_, 429) => "throttled",
                (HttpStatusCode.ServiceUnavailable, _) or (_, 503) when retry is not null => "maintenance",
                (HttpStatusCode.PreconditionFailed, 412) when method == HttpMethod.Get && requiredStore.HasValue => "simulator_identity_unverified",
                (HttpStatusCode.OK, not 200) when method == HttpMethod.Get => "invalid-response",
                (HttpStatusCode.OK, 200) when method == HttpMethod.Get && requiredStore.HasValue && store != requiredStore => "simulator_identity_unverified",
                _ => null
            };
            return new(true, status, bytes, failure) { RetryAfter = retry };
        }
        catch (HttpRequestException error)
        {
            return new MarketplaceHttpResult(true,null,null,"unavailable") {ResponseEnded=error.HttpRequestError==HttpRequestError.ResponseEnded};
        }
        catch (OperationCanceledException) when (!token.IsCancellationRequested) { return new(true, null, null, "unavailable"); }
    }

    private static (int? Code, Guid? Store) ResponseIdentity(byte[]? bytes)
    {
        if (bytes is null) return (null, null);
        try
        {
            using var response = JsonDocument.Parse(bytes, new JsonDocumentOptions { AllowDuplicateProperties = false, MaxDepth = 16 });
            if (response.RootElement.ValueKind != JsonValueKind.Object || !response.RootElement.TryGetProperty("meta", out var meta) ||
                meta.ValueKind != JsonValueKind.Object || !meta.TryGetProperty("code", out var code) ||
                code.ValueKind != JsonValueKind.Number || !code.TryGetInt32(out var status)) return (null, null);
            Guid? store = meta.TryGetProperty("simulator_id", out var value) && value.ValueKind == JsonValueKind.String &&
                value.TryGetGuid(out var identity) && identity != Guid.Empty ? identity : null;
            return (status, store);
        }
        catch (JsonException) { return (null, null); }
    }
}
