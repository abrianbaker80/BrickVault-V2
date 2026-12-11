namespace BrickVault.Api;

internal static class IntakeStationRoutes
{
    private const string AgentRoute = "/intake-station-agent";
    private const string ScaleFailure = "X-BrickVault-Scale-Failure";
    private const string ScaleDiagnostics = "X-BrickVault-Scale-Diagnostics";
    internal const string AgentPath = "/api/v1" + AgentRoute;

    public static void Map(RouteGroupBuilder api, IntakeStations stations)
    {
        var owner = api.MapGroup("/intake-stations");
        owner.AddEndpointFilter(async (invocation, next) =>
        {
            var context = invocation.HttpContext;
            ((Session)context.Items[typeof(Session)]!).RequireWorkspace(context.Request.Headers);
            return await next(invocation);
        });
        owner.MapGet("", async (CancellationToken ct) => new { stations = await stations.List(ct) });
        owner.MapPost("", async (HttpContext c, CancellationToken ct) =>
            await stations.Create(await Read<StationCreateRequest>(c, ct), Correlation(c), ct));
        owner.MapPost("/{stationId:guid}/revoke", (HttpContext c, Guid stationId, CancellationToken ct) =>
            stations.Revoke(stationId, Correlation(c), ct));
        owner.MapGet("/jobs", async (HttpContext c, Guid receiptId, CancellationToken ct) =>
            new { jobs = await stations.LabelHistory(receiptId, Correlation(c), ct) });
        owner.MapGet("/{stationId:guid}/jobs", async (HttpContext c, Guid stationId, Guid? receiptId, CancellationToken ct) =>
            new { jobs = (await stations.Jobs(stationId, receiptId, Correlation(c), ct)).Select(job => ForClient(c, job)) });
        owner.MapPost("/{stationId:guid}/jobs", async (HttpContext c, Guid stationId, CancellationToken ct) =>
            ForClient(c, await stations.Queue(stationId, await Read<StationJobRequest>(c, ct), Correlation(c), ct)));
        owner.MapGet("/{stationId:guid}/jobs/{jobId:guid}", async (HttpContext c, Guid stationId, Guid jobId, CancellationToken ct) =>
            ForClient(c, await stations.GetJob(stationId, jobId, Correlation(c), ct)));
        owner.MapPost("/{stationId:guid}/jobs/{jobId:guid}/release", async (HttpContext c, Guid stationId, Guid jobId, CancellationToken ct) =>
            await stations.ChangeHeldLabel(stationId, jobId, await Read<StationReleaseRequest>(c, ct), Correlation(c), ct));
        owner.MapPost("/{stationId:guid}/jobs/{jobId:guid}/cancel", (HttpContext c, Guid stationId, Guid jobId, CancellationToken ct) =>
            stations.ChangeHeldLabel(stationId, jobId, null, Correlation(c), ct));
        owner.MapPost("/{stationId:guid}/jobs/{jobId:guid}/review", async (HttpContext c, Guid stationId, Guid jobId, CancellationToken ct) =>
            await stations.Review(stationId, jobId, await Read<StationReviewRequest>(c, ct), Correlation(c), ct));

        var agent = api.MapGroup(AgentRoute);
        agent.MapPost("/pair", async (HttpContext c, CancellationToken ct) =>
        {
            stations.LimitPairingAttempts();
            return await stations.Pair(await Read<StationPairRequest>(c, ct), Correlation(c), ct);
        });
        agent.MapPost("/poll", async (HttpContext c, CancellationToken ct) =>
            new { job = await stations.Poll(Bearer(c), await Read<StationPollRequest>(c, ct), Correlation(c), ct) });
        agent.MapPost("/jobs/{jobId:guid}/result", async (HttpContext c, Guid jobId, CancellationToken ct) =>
        {
            var failure = c.Request.Headers.TryGetValue(ScaleFailure, out var value) ? value.ToString() : null;
            var job = await stations.Result(Bearer(c), jobId, await Read<StationResultRequest>(c, ct), failure, Correlation(c), ct);
            return new { jobId = job.Id, job.State };
        });
    }

    private static StationJobView ForClient(HttpContext context, StationJobView job) =>
        job.State == "failed_before_effect" && (job.Kind is IntakeStationContract.Tare or IntakeStationContract.Sample) &&
        context.Request.Headers[ScaleDiagnostics] != "1" ? job with { Evidence = null } : job;

    private static Guid Correlation(HttpContext c) => (Guid)c.Items[typeof(Guid)]!;

    private static string Bearer(HttpContext c)
    {
        var values = c.Request.Headers.Authorization;
        if (values.Count != 1 || values[0] is not { } value ||
            !value.StartsWith("Bearer ", StringComparison.Ordinal) || !IntakeStationContract.Token(value[7..]))
            throw IntakeStationContract.Credential();
        return value[7..];
    }

    private static async Task<T> Read<T>(HttpContext c, CancellationToken ct) where T : class
    {
        if (!c.Request.HasJsonContentType()) throw new Fault(415, "json_required", "Use the application/json content type.");
        return await c.Request.ReadFromJsonAsync<T>(Wire.Json, ct) ?? throw IntakeStationContract.Invalid();
    }
}
