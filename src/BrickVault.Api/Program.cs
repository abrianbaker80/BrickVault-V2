using System.Reflection;
using System.Text.Json;
using BrickVault.Api;
using Microsoft.AspNetCore.Http.Features;
using Npgsql;

try
{
    await using var db = Foundation.Database(args.FirstOrDefault() ?? "");
    using var shutdown = new CancellationTokenSource();
    Console.CancelKeyPress += (_, e) => { e.Cancel = true; shutdown.Cancel(); };
    var token = shutdown.Token;
    if (args is ["migrate"] or ["migrate", "--to", _])
    {
        var target = args.Length == 1 ? Migration.Current : int.Parse(args[2],
            System.Globalization.CultureInfo.InvariantCulture);
        await Migration.Apply(db, target, token);
        Console.WriteLine($"foundation_schema version={target}");
        return 0;
    }
    await Migration.Check(db, token);
    if (args is ["identify-publication-simulator", "--port", var identifyPort])
    {
        if (!PositiveNumber(identifyPort, 1024, 65535, out var port)) throw new StartupFault("invalid_simulator_port");
        Console.WriteLine(await new Publication(db).IdentifySimulator(port, token));
        return 0;
    }
    if (args is ["qualify-restored-publisher", "--port", var recoveryPort])
    {
        if (!PositiveNumber(recoveryPort, 1024, 65535, out var port)) throw new StartupFault("invalid_simulator_port");
        Console.WriteLine(JsonSerializer.Serialize(await new Publication(db).QualifyRestoredPublisher(port, token), Wire.Json));
        return 0;
    }
    if (args.FirstOrDefault() == "publish-simulator")
    {
        if (args.Length is not (3 or 5) || args[1] != "--port" ||
            !int.TryParse(args[2], System.Globalization.NumberStyles.None, System.Globalization.CultureInfo.InvariantCulture,
                out var port) || port is < 1024 or > 65535)
            throw new StartupFault("invalid_simulator_publication");
        Guid? selected = null;
        if (args.Length == 5)
        {
            if (args[3] != "--intent-id" || !Guid.TryParseExact(args[4], "D", out var id) || id == Guid.Empty)
                throw new StartupFault("invalid_simulator_publication");
            selected = id;
        }
        var publisher = new Publication(db);
        var work = await publisher.Dispatch(port, selected, token);
        if (selected is null && work.Status == "idle") work = await publisher.DispatchShipment(port, token);
        Console.WriteLine(JsonSerializer.Serialize(work, Wire.Json));
        return 0;
    }
    var admission = new MarketplaceAdmission(db);
    var inventoryReconciliation = new InventoryReconciliation(db, admission);
    if (args is ["collect-inventory-reconciliation", "--port", var coveragePort])
    {
        if (!PositiveNumber(coveragePort, 1024, 65535, out var port)) throw new StartupFault("invalid_simulator_arguments");
        var result = await inventoryReconciliation.Collect(port, token);
        Console.WriteLine(JsonSerializer.Serialize(result, Wire.Json));
        return 0;
    }
    if (args is ["configure-marketplace-admission", "--daily-limit", var dailyLimit, "--order-reserve", var orderReserve, .. var confirmation]
        && (confirmation.Length == 0 || confirmation is ["--confirm-restored-policy"]))
    {
        if (!PositiveNumber(dailyLimit, 2, 100000, out var limit) || !PositiveNumber(orderReserve, 0, limit - 1, out var reserve))
            throw new StartupFault("invalid_simulator_admission_policy");
        await admission.Configure(limit, reserve, confirmation.Length == 1, token);
        return 0;
    }
    if (args is ["hint-simulated-order", "--order-id", var hintedOrder, "--hint-id", var hintIdentifier])
    {
        if (!OrderRevisions.ParseOrderId(hintedOrder, out var orderId) || !Guid.TryParseExact(hintIdentifier, "D", out var hintId) || hintId == Guid.Empty)
            throw new StartupFault("invalid_simulator_order_hint");
        var added = await new OrderRevisions(db).Hint(orderId, hintId, token);
        Console.WriteLine(JsonSerializer.Serialize(new { added }, Wire.Json));
        return 0;
    }
    if (args is ["read-order", "--port", var detailPort, "--order-id", var detailOrder, "--request-id", var detailRequest])
    {
        if (!int.TryParse(detailPort, System.Globalization.NumberStyles.None, System.Globalization.CultureInfo.InvariantCulture,
                out var port) || port is < 1024 or > 65535 || !OrderRevisions.ParseOrderId(detailOrder, out var id) ||
            !Guid.TryParseExact(detailRequest, "D", out var request) || request == Guid.Empty)
            throw new StartupFault("invalid_simulator_arguments");
        using var simulator = new SimulatedOrderDetailClient(port, admission);
        var result = await new OrderRevisions(db).Read(id, request, simulator, token);
        Console.WriteLine(JsonSerializer.Serialize(result, Wire.Json));
        return 0;
    }
    if (args is ["discover-orders", "--port", var orderPort, "--sweep-id", var orderSweep])
    {
        if (!int.TryParse(orderPort, System.Globalization.NumberStyles.None, System.Globalization.CultureInfo.InvariantCulture,
                out var port) || port is < 1024 or > 65535 || !Guid.TryParseExact(orderSweep, "D", out var id) || id == Guid.Empty)
            throw new StartupFault("invalid_simulator_arguments");
        using var simulator = new SimulatedOrderClient(port, admission);
        var result = await new OrderDiscovery(db).Discover(id, simulator, token);
        Console.WriteLine(JsonSerializer.Serialize(result, Wire.Json));
        return 0;
    }
    if (args is ["discover-orders-if-due" or "collect-orders-if-due", "--port", var scheduledPort, "--interval-seconds", var scheduledSeconds])
    {
        if (!int.TryParse(scheduledPort, System.Globalization.NumberStyles.None, System.Globalization.CultureInfo.InvariantCulture,
                out var port) || port is < 1024 or > 65535 ||
            !int.TryParse(scheduledSeconds, System.Globalization.NumberStyles.None, System.Globalization.CultureInfo.InvariantCulture,
                out var seconds) || seconds is < 10 or > 86400)
            throw new StartupFault("invalid_simulator_schedule");
        using var simulator = new SimulatedOrderClient(port, admission);
        var discovery = await new OrderDiscovery(db).DiscoverIfDue(simulator, seconds, token);
        if (args[0] == "discover-orders-if-due") Console.WriteLine(JsonSerializer.Serialize(discovery, Wire.Json));
        else
        {
            using var detail = new SimulatedOrderDetailClient(port, admission);
            var intake = await new OrderRevisions(db).ReadIfDue(seconds, detail, token);
            Console.WriteLine(JsonSerializer.Serialize(new { discovery, intake,
                retryAfterSeconds = Math.Min(discovery.RetryAfterSeconds, intake.RetryAfterSeconds) }, Wire.Json));
        }
        return 0;
    }
    if (args is ["observe-inventory", "--port", var portText, "--sweep-id", var sweepText])
    {
        if (!int.TryParse(portText, System.Globalization.NumberStyles.None, System.Globalization.CultureInfo.InvariantCulture,
                out var port) || port is < 1 or > 65535 || !Guid.TryParseExact(sweepText, "D", out var id) || id == Guid.Empty)
            throw new StartupFault("invalid_simulator_arguments");
        using var simulator = new SimulatedInventoryClient(port, admission);
        var result = await new InventoryObservations(db).Observe(id, simulator, token);
        Console.WriteLine(JsonSerializer.Serialize(result, Wire.Json));
        return 0;
    }
    if (args is ["worker"])
    {
        await Worker.Run(db, token);
        return 0;
    }
    if (args is not ["serve"]) throw new InvalidOperationException("Unknown invocation.");
    var settings = Foundation.Gateway();
    var sessions = new Sessions(db, settings);
    using var intakeStations = new IntakeStations(db, settings);
    var references = new References(db);
    var locationRegistry = new LocationRegistry(db);
    var capacities = new LocationCapacities(db);
    var receiving = new Receiving(db);
    var intakeReceipts = new IntakeReceiptEvidence(db);
    var offerTargets = new OfferTargetPreviews(db);
    var observations = new InventoryObservations(db);
    var orderDiscovery = new OrderDiscovery(db);
    var orderRevisions = new OrderRevisions(db);
    var lotOwnership = new LotOwnership(db);
    var publication = new Publication(db);
    var fulfillment = new FulfillmentOrders(db);
    var custody = new FulfillmentCustody(db);
    var openingPicks = new OpeningPicks(db);
    var reservations = new OpeningReservations(db);
    var shipping = new FulfillmentShipping(db);
    var customerDemand = new CustomerDemand(db);
    var setInspections = new SetPositionInspections(db);
    var counts = new StockCounts(db);
    var openingCounts = new OpeningCounts(db);
    var closeShortages = new StockShortageClosures(db);
    var holds = new BuildHolds(db);
    var buildProjects = new BuildProjects(db);
    var adjustmentReviews = new StockAdjustmentReviews(db);
    var stockLosses = new StockLosses(db);
    var stockPartOuts = new StockPartOuts(db);
    var recoverLoss = new StockLossRecoveries(db);
    var recounts = new Recounts(db);
    var bins = new BinStock(db);
    var inventory = new StockRegister(db);
    var positionTimelines = new StockPositionTimelines(db);
    var quarantines = new StockQuarantines(db);
    var receiptLots = new StockReceiptLots(db);
    var draftBacking = new DraftBackingWithdrawals(db);
    var transfers = new Transfers(db);
    var finishedTransfers = new FinishedTransfers(db);
    var finishedInspections = new FinishedInspections(db);
    var finishedDispositions = new FinishedDispositions(db);
    var finishedDrafts = new FinishedDrafts(db);
    var builder = WebApplication.CreateSlimBuilder(new WebApplicationOptions
    {
        Args = [], EnvironmentName = "Development", ContentRootPath = AppContext.BaseDirectory
    });
    // Bind only to the explicit loopback endpoint. Do not consume ambient Kestrel/URL configuration.
    builder.Configuration.Sources.Clear();
    builder.Logging.ClearProviders();
    builder.WebHost.ConfigureKestrel(server =>
    {
        server.AddServerHeader = false;
        server.Limits.MaxRequestBodySize = 16384;
        server.Listen(settings.Listener);
    });
    var app = builder.Build();
    app.Use(async (ctx, next) =>
    {
        var correlation = Guid.NewGuid();
        ctx.Items[typeof(Guid)] = correlation;
        ctx.Response.Headers["X-Correlation-Id"] = correlation.ToString();
        ctx.Response.Headers.CacheControl = "no-store";
        ctx.Response.Headers.XContentTypeOptions = "nosniff";
        try
        {
            if (!sessions.TrustedGateway(ctx)) throw new Fault(403, "gateway_denied", "Private gateway access is required.");
            if (ctx.Request.Path.StartsWithSegments("/api"))
            {
                var isRead = HttpMethods.IsGet(ctx.Request.Method) || HttpMethods.IsHead(ctx.Request.Method);
                if (ctx.Request.Path.StartsWithSegments(IntakeStationRoutes.AgentPath))
                {
                    if (ctx.Request.Headers.ContainsKey("Origin") || ctx.Request.Headers.ContainsKey("Cookie"))
                        throw IntakeStationContract.Credential();
                }
                else
                {
                    if (!isRead) sessions.RequireOrigin(ctx);
                    if (!(ctx.Request.Path == "/api/v1/session" && HttpMethods.IsPost(ctx.Request.Method)))
                        ctx.Items[typeof(Session)] = await sessions.Authenticate(ctx, !isRead, ctx.RequestAborted);
                    await Migration.Check(db, ctx.RequestAborted);
                }
            }
            await next(ctx);
        }
        catch (OperationCanceledException) when (ctx.RequestAborted.IsCancellationRequested) { }
        catch (Exception error) when (!ctx.Response.HasStarted)
        {
            var fault = error switch
            {
                Fault known => known,
                JsonException => new Fault(400, "invalid_json", "The request must match the version 1 JSON contract."),
                BadHttpRequestException { StatusCode: StatusCodes.Status413PayloadTooLarge } => new Fault(413,
                    "request_too_large", "This request exceeds the allowed size. Reduce the payload and submit it again."),
                BadHttpRequestException bad => new Fault(bad.StatusCode, "invalid_request", "The request could not be read."),
                PostgresException { ConstraintName: "opening_project_stock_in_scope" } =>
                    new Fault(409, "opening_project_stock_in_scope", "Choose individual stock positions. Inspect checked-out pieces in Projects."),
                PostgresException { ConstraintName: "figure_pending" } => new Fault(409, "figure_pending",
                    "Complete this bag in Add Part → Awaiting Parts before putting it away."),
                PostgresException { ConstraintName: "figure_destination" } => new Fault(409,"bin_confirmation_mismatch","Check the destination bin."),
                PostgresException { ConstraintName: "figure_bin" } => new Fault(409,"figure_bin","Confirm the current source bin code."),
                PostgresException pg when pg.ConstraintName is "figure_bag" or "figure_revision" or "figure_catalog" or
                    "figure_source" or "figure_currency" or "figure_output" or "figure_input" or "figure_cost" =>
                    new Fault(409,pg.ConstraintName,"Review the bag, current catalog and available replacement stock before trying again."),
                PostgresException { ConstraintName: "finished_return_bin_required" } => new Fault(409,
                    "finished_return_bin_required", "Return the picked finished item to this bin before archiving it."),
                PostgresException { ConstraintName: "finished_return_catalog_required" } => new Fault(409,
                    "finished_return_catalog_required", "Return the picked finished item before changing its catalog identity."),
                PostgresException { ConstraintName: "storage_fit_conflict" } => new Fault(409, "storage_fit_conflict",
                    "The current bin rules or available space prevent this placement. Recheck the item and choose a suitable bin."),
                PostgresException { ConstraintName: "storage_rule_stale" } => new Fault(409, "storage_rule_stale",
                    "The item, bin or setting has changed. Refresh before saving."),
                PostgresException pg when BinLocks.Rejection(pg.ConstraintName) is { } rejected => rejected,
                PostgresException { ConstraintName: "project_inspection_required" } pg => BuildHolds.Rejection(pg)!,
                PostgresException { ConstraintName: "customer_demand_priority" } => new Fault(409, "customer_demand_priority",
                    "An open buyer commitment has priority at this position. Review it before changing project holds."),
                PostgresException { ConstraintName: "buyer_reserved_stock_unavailable" } => new Fault(409, "buyer_reserved_stock_unavailable",
                    "That change would take stock reserved for a buyer. Review the buyer commitment first."),
                NpgsqlException or TimeoutException or InvalidOperationException => new Fault(503, "foundation_unavailable",
                    "The foundation service is unavailable. Retry the same command after recovery."),
                _ => new Fault(500, "request_failed", "The request could not be completed.")
            };
            // Log a classified outcome and generated identifier only. Exceptions, headers, paths and data can contain secrets.
            if (fault.Status >= 500) Console.Error.WriteLine($"foundation_request {fault.Code} correlation={correlation:D}");
            ctx.Response.StatusCode = fault.Status;
            if (ctx.Request.Path != "/internal/ready")
            {
                var response = fault.Capacity is not null
                    ? LocationCapacities.FormatError(fault, correlation, ctx.Request.Headers)
                    : LocationRegistry.WireError(ctx.Request, fault, correlation);
                await ctx.Response.WriteAsJsonAsync(response, Wire.Json, ctx.RequestAborted);
            }
        }
    });
    app.MapGet("/internal/ready", async (HttpContext c, CancellationToken ct) =>
    {
        if (!sessions.TrustedReadiness(c)) return Results.StatusCode(StatusCodes.Status403Forbidden);
        await Migration.Check(db, ct);
        return Results.NoContent();
    });
    var api = app.MapGroup("/api/v1");
    IntakeStationRoutes.Map(api, intakeStations);
    api.MapPost("/session", (HttpContext c, CancellationToken ct) => sessions.Login(c, ct));
    api.MapGet("/session", (HttpContext c) => (Session)c.Items[typeof(Session)]!);
    api.MapDelete("/session", async (HttpContext c, CancellationToken ct) =>
    {
        await sessions.Logout(c, ct);
        return Results.NoContent();
    });
    var fulfillmentReads = api.MapGroup("/fulfillment").AddEndpointFilter(async (context,next) =>
    {
        var http = context.HttpContext;
        ((Session)http.Items[typeof(Session)]!).RequireWorkspace(http.Request.Headers);
        return await next(context);
    });
    fulfillmentReads.MapGet("/opening-picks/{runId:guid}/{orderId:guid}",
        (Guid runId, Guid orderId, CancellationToken ct) => openingPicks.Get(runId, orderId, ct));
    api.MapPost("/fulfillment/opening-handoffs", (HttpContext c, CancellationToken ct) =>
        Save<OpeningHandoffCommand>(c, openingPicks.Handoff, ct));
    api.MapPost("/fulfillment/opening-packs", (HttpContext c, CancellationToken ct) =>
        Save<OpeningPackCommand>(c, openingPicks.Pack, ct));
    api.MapPost("/fulfillment/opening-reservations", (HttpContext c, CancellationToken ct) =>
        Save<OpeningReservationCommand>(c, reservations.Save, ct));
    api.MapPost("/fulfillment/opening-picks", (HttpContext c, CancellationToken ct) =>
        Save<OpeningPickCommand>(c, openingPicks.Save, ct));
    fulfillmentReads.MapGet("/orders", (string? filter,string? before,int? limit,CancellationToken ct) => fulfillment.Queue(filter,before,limit,ct));
    fulfillmentReads.MapGet("/orders/{orderId}", (string orderId,string? before,HttpContext c,CancellationToken ct) =>
        fulfillment.Detail(orderId, before, ct, FinishedFulfillmentSource.Version(c)));
    api.MapPost("/fulfillment/address-reviews",(HttpContext c,CancellationToken ct)=>Save<FulfillmentAddressCommand>(c,fulfillment.ReviewAddress,ct));
    static bool FinishedHandoff(HttpContext c) =>
        c.Request.Headers["X-BrickVault-Finished-Handoff"].ToString() == "1" &&
        c.Request.Headers["X-BrickVault-Handoff-Labels"].ToString() == "1" &&
        FinishedFulfillmentSource.Version(c) >= 3;
    static bool FinishedReturns(HttpContext c) => FinishedHandoff(c) &&
        c.Request.Headers["X-BrickVault-Finished-Manifest"].ToString() == "1" &&
        c.Request.Headers["X-BrickVault-Finished-Returns"].ToString() == "1";
    fulfillmentReads.MapGet("/orders/{orderId}/custody",(string orderId,HttpContext c,CancellationToken ct) =>
        custody.Get(orderId, ct, FinishedFulfillmentSource.Version(c),
            c.Request.Headers["X-BrickVault-Handoff-Labels"].ToString() == "1",
            c.Request.Headers["X-BrickVault-Finished-Return-Bins"].ToString() == "1",
            c.Request.Headers["X-BrickVault-Finished-Return-Review"].ToString() == "1", FinishedHandoff(c),
            c.Request.Headers["X-BrickVault-Finished-Manifest"].ToString() == "1", FinishedReturns(c)));
    fulfillmentReads.MapGet("/orders/{orderId}/finished/{packId:guid}/sale-shares",
        (string orderId, Guid packId, HttpContext c, CancellationToken ct) =>
            custody.SaleShares(orderId, packId, FinishedFulfillmentSource.Version(c), ct));
    api.MapPost("/fulfillment/orders/{orderId}/custody/commands",(string orderId,HttpContext c,CancellationToken ct)=>
        Save<FulfillmentCommand>(c,(cmd,correlation,t)=>
            ((cmd.Action == "finished-return" && (!FinishedReturns(c) || c.Request.Headers["X-BV-Location-Contract"].ToString() != "2")) ||
             (cmd.Action == "finished-restore" && cmd.Inspection == "quarantine" &&
              c.Request.Headers["X-BrickVault-Finished-Return-Review"].ToString() != "1") ||
             (cmd.Action is "finished-pick" or "finished-restore" && FinishedFulfillmentSource.Version(c) < 2) ||
             (cmd.Action is "finished-pack" or "finished-unpack" && FinishedFulfillmentSource.Version(c) < 3))
                ? throw new Fault(426, "finished_fulfillment_upgrade_required", "Update Workbench to move finished units.")
                : custody.Save(orderId,cmd,correlation,t,FinishedHandoff(c)),ct));
    fulfillmentReads.MapGet("/orders/{orderId}/shipping",(string orderId,Guid? before,HttpContext c,CancellationToken ct) =>
    {
        const string header = "X-BrickVault-Finished-Postage";
        var supported = c.Request.Headers[header].ToString() == "1";
        if (supported) c.Response.Headers[header] = "1";
        return shipping.Page(orderId, before, ct, FinishedFulfillmentSource.Version(c), supported);
    });
    fulfillmentReads.MapGet("/orders/{orderId}/refunds",(string orderId,CancellationToken ct)=>shipping.Refunds(orderId,ct));
    api.MapPost("/fulfillment/refund-reviews",(HttpContext c,CancellationToken ct)=>Save<FulfillmentRefundCommand>(c,shipping.ReviewRefund,ct));
    api.MapPost("/fulfillment/closures",(HttpContext c,CancellationToken ct)=>Save<FulfillmentClosureCommand>(c,shipping.CloseMissing,ct));
    api.MapPost("/fulfillment/documents",(HttpContext c,CancellationToken ct)=>Save<ShippingDocumentCommand>(c,shipping.Document,ct));
    api.MapPost("/fulfillment/postage",(HttpContext c,CancellationToken ct)=>Save<ParcelPostageCommand>(c,shipping.Postage,ct,FulfillmentShipping.MaxPostageRequestBytes));
    api.MapGet("/fulfillment/orders/{orderId}/documents/{documentId:guid}/{view}",async (string orderId,Guid documentId,string view,Guid? workspaceId,HttpContext c,CancellationToken ct)=>
    {
        var session = (Session)c.Items[typeof(Session)]!;
        if(workspaceId != session.WorkspaceId) throw new Fault(409,"workspace_mismatch","Open the document from its original workspace.");
        if(c.Request.Headers.ContainsKey("X-Workspace-Id")) session.RequireWorkspace(c.Request.Headers);
        if(view is not ("print" or "label")) throw Fault.Invalid();
        var file=await shipping.File(orderId,documentId,view=="label",ct);
        c.Response.Headers.ContentSecurityPolicy="sandbox allow-modals; default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'";
        return Results.File(file.Bytes,file.Type,file.DownloadName);
    });
    fulfillmentReads.MapGet("/orders/{orderId}/dispatch",(string orderId,CancellationToken ct)=>publication.ShipmentJournal(orderId,ct));
    api.MapPost("/fulfillment/dispatch-reviews",(HttpContext c,CancellationToken ct)=>Save<FulfillmentDispatchCommand>(c,publication.ResolveShipment,ct));
    api.MapGet("/fulfillment/commands/{commandId:guid}",(Guid commandId,HttpContext c,CancellationToken ct)=>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        return shipping.CommandReceipt(commandId,ct);
    });
    api.MapGet("/workspace", (HttpContext c, CancellationToken ct) =>
        references.Workspace(ct, c.Request.Query["audit"] == "all", SetContentsContract.Negotiate(c), PurchaseInvoices.Negotiate(c)));
    api.MapPost("/catalog", (HttpContext c, CancellationToken ct) => Save<CatalogCommand>(c, references.Save, ct));
    api.MapPost("/finished-drafts/ownership", (HttpContext c, CancellationToken ct) =>
    {
        LotOwnership.RequireOwnership(c);
        return Save<FinishedOwnershipCommand>(c, lotOwnership.SaveFinished, ct, 32 * 1024);
    });
    api.MapGet("/finished-drafts/{positionId:guid}/ownership", (Guid positionId, int? before, HttpContext c, CancellationToken ct) =>
    {
        LotOwnership.RequireOwnership(c);
        return lotOwnership.FinishedHistory(positionId, before, ct);
    });
    api.MapPost("/finished-drafts", (HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        FinishedDrafts.Require(c);
        return Save<FinishedDraftCommand>(c, finishedDrafts.Save, ct);
    });
    api.MapGet("/finished-drafts/{positionId:guid}", (Guid positionId, int? before, HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        FinishedDrafts.Require(c);
        c.Response.Headers[FinishedDrafts.Header] = "1";
        c.Response.Headers["X-BrickVault-Finished-Estimate"] = "1";
        c.Response.Headers["X-BrickVault-Finished-Comparison"] = "1";
        c.Response.Headers["X-BrickVault-Inventory-Orders"] = "1";
        c.Response.Headers[LotOwnership.FinishedHeader] = "1";
        return finishedDrafts.History(positionId, before, ct);
    });
    api.MapGet("/finished-drafts/{positionId:guid}/comparison", (Guid positionId, Guid offerId, string inventoryId,
        HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        FinishedDrafts.Require(c);
        return lotOwnership.CompareFinished(positionId, offerId, inventoryId, ct, c.Request.Headers[LotOwnership.FinishedHeader] == "1");
    });
    api.MapGet("/finished-drafts/{positionId:guid}/estimate", (Guid positionId, Guid offerId, HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        FinishedDrafts.Require(c);
        return buildProjects.DraftEstimate(positionId, offerId, ct);
    });
    api.MapPost("/finished-dispositions", (HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        FinishedStock.Require(c);
        FinishedInspectionStatus.Require(c);
        FinishedDispositions.Require(c);
        return Save<FinishedDispositionCommand>(c, (cmd, correlation, token) =>
        {
            if (cmd.ReducedOfferId is not null || cmd.ReducedDraftVersion is not null) FinishedDrafts.Require(c);
            return finishedDispositions.Save(cmd, correlation, token);
        }, ct);
    });
    api.MapPost("/finished-inspections", (HttpContext c, CancellationToken ct) =>
        Save<FinishedInspectionCommand>(c, (cmd, correlation, token) => finishedInspections.Save(cmd, correlation, token, FinishedDispositions.Supported(c)), ct));
    api.MapGet("/finished-inspections/{positionId:guid}", async (Guid positionId, int? before, HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        var history = await finishedInspections.History(positionId, before, ct);
        if (history.Disposition is not null) FinishedDispositions.Require(c);
        return history;
    });
    api.MapPost("/finished-transfers", (HttpContext c, CancellationToken ct) =>
        Save<FinishedTransferCommand>(c, (cmd, correlation, token) => finishedTransfers.Save(cmd, correlation, token, FinishedDispositions.Supported(c)), ct));
    api.MapGet("/finished-transfers/{positionId:guid}", async (Guid positionId, int? before, HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        var history = await finishedTransfers.History(positionId, before, ct);
        c.Response.Headers[FinishedDrafts.Header] = "1";
        if (history.Rows.Any(r => r.Disposition?.ReducedOfferId is not null)) FinishedDrafts.Require(c);
        if (history.InspectionVersion > 0) FinishedInspectionStatus.Require(c);
        if (history.Disposition is not null) FinishedDispositions.Require(c);
        return history;
    });
    api.MapPost("/build-projects/use", (HttpContext c, CancellationToken ct) =>
        Save<ProjectUseCommand>(c, (input, correlation, token) =>
        {
            if (input.OpeningInputs is not null)
            {
                BuildProjects.RequireOpeningUse(c);
                if (input.Output is not null) BuildProjects.RequireOpeningFinished(c);
            }
            return buildProjects.RecordUse(input, correlation, token);
        }, ct, 1024 * 1024));
    api.MapGet("/build-projects/{projectId:guid}/use/{commandId:guid}", async (Guid projectId, Guid commandId, HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        var evidence = await buildProjects.UseEvidence(projectId, commandId, ct, c.Request.Headers["X-BrickVault-Project-Sources"] == "1");
        if (evidence.OpeningMaterials is not null)
        {
            BuildProjects.RequireOpeningUse(c);
            if (evidence.Command.Output is not null) BuildProjects.RequireOpeningFinished(c);
        }
        if (evidence.Command.Output is not null) FinishedStock.Require(c);
        return evidence;
    });
    var projectCustody = new ProjectCustody(db);
    api.MapPost("/build-projects/custody", (HttpContext c, CancellationToken ct) =>
        Save<ProjectCustodyCommand>(c, projectCustody.Save, ct));
    api.MapGet("/build-projects/{projectId:guid}/custody", async (Guid projectId, int through, Guid? before, HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        var page = await buildProjects.Movements(projectId, through, before, ct);
        if (page.Entries.Any(row => row.Kind == "project-output")) FinishedStock.Require(c);
        if (c.Request.Headers["X-BrickVault-Project-Use"] != "1" && page.Entries.Any(row => row.Kind == "project-use"))
            throw new Fault(426, "project_use_upgrade_required", "Update Workbench to review permanent project movements.");
        return page;
    });
    api.MapGet("/build-projects/{projectId:guid}/custody/{commandId:guid}", async (Guid projectId, Guid commandId, HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        var evidence = await projectCustody.Get(projectId, commandId, ct);
        if (c.Request.Headers["X-BrickVault-Project-Use"] != "1" && evidence.Command.ReviewedCatalogRevision.HasValue)
            throw new Fault(426, "project_use_upgrade_required", "Update Workbench to review the catalog inspection.");
        return evidence;
    });
    api.MapGet("/build-projects", async (HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        var snapshot = await buildProjects.Snapshot(ct, c.Request.Headers["X-BrickVault-Project-Putaway"] == "1");
        if (snapshot.Projects.Any(p => p.Lines.Any(l => l.OpeningReservations?.Any(h => h.CheckedOut > 0) == true)))
            OpeningProjectCustody.Require(c);
        c.Response.Headers[OpeningProjectCustody.Header] = "1";
        c.Response.Headers[BuildProjects.OpeningUseHeader] = "1";
        c.Response.Headers[BuildProjects.OpeningFinishedHeader] = "1";
        if ((c.Request.Headers["X-BrickVault-Project-Opening-Reservations"] != "1" ||
             c.Request.Headers["X-BrickVault-Project-Holds"] != "1") &&
            snapshot.Projects.Any(p => p.Lines.Any(l => l.OpeningReservations is not null)))
            throw new Fault(426, "project_opening_upgrade_required", "Update Workbench to see reserved opening pieces.");
        if (c.Request.Headers["X-BrickVault-Project-Opening-Links"] != "1")
        {
            if (snapshot.Projects.Any(p => p.Lines.Any(l => l.LinkedOpeningQuantity.HasValue)))
                throw new Fault(426, "project_opening_upgrade_required", "Update Workbench to review linked opening holds.");
            snapshot = snapshot with { Projects = snapshot.Projects.Select(p => p with
            {
                Lines = p.Lines.Select(l => l with { OpeningClaimQuantity = null }).ToArray()
            }).ToArray() };
        }
        var hasFinished = snapshot.Projects.Any(p => p.UseCommandId is not null && p.Workflow?.PermanentUse == "resale");
        if (c.Request.Headers["X-BrickVault-Project-Use"] != "1" && snapshot.Projects.Any(p => p.UseCommandId is not null))
            throw new Fault(426, "project_use_upgrade_required", "Update Workbench to see the pieces already used in a build.");
        if (c.Request.Headers["X-BrickVault-Project-Workflow"] != "1" || c.Request.Headers["X-BrickVault-Project-Holds"] != "1")
            snapshot = snapshot.WithoutWorkflow();
        if (hasFinished) FinishedStock.Require(c);
        if (c.Request.Headers["X-BrickVault-Project-Custody"] != "1")
            snapshot = snapshot with { Projects = snapshot.Projects.Select(p => p with
            {
                Lines = p.Lines.Select(l => l with { Holds = l.Holds.Select(h => h.WithoutCustody()).ToArray() }).ToArray()
            }).ToArray() };
        if (c.Request.Headers["X-BrickVault-Project-Holds"] == "1") return Results.Ok(snapshot);
        return Results.Ok(snapshot.WithoutProjectHolds());
    });
    api.MapGet("/build-projects/{projectId:guid}/opening-holds", (Guid projectId, int projectRevision,
        Guid catalogId, int catalogRevision, Guid? after, HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        return buildProjects.OpeningHolds(projectId, projectRevision, catalogId, catalogRevision, after, ct);
    });
    api.MapGet("/build-projects/{projectId:guid}/opening-reservations", (Guid projectId, Guid? after,
        HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        OpeningProjectCustody.Require(c);
        return buildProjects.OpeningReservationHistory(projectId, after, ct);
    });
    api.MapGet("/build-projects/{projectId:guid}/opening-reservations/{commandId:guid}", async (Guid projectId,
        Guid commandId, HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        var entry = await buildProjects.OpeningReservation(projectId, commandId, ct);
        if (entry.Command.ProjectLocationId.HasValue) OpeningProjectCustody.Require(c);
        return entry;
    });
    api.MapPost("/build-projects/opening-reservations", (HttpContext c, CancellationToken ct) =>
        Save<ProjectOpeningReservationCommand>(c, (input, correlation, token) =>
        {
            if (input.Action is "checkout" or "return") OpeningProjectCustody.Require(c);
            return buildProjects.SaveOpeningReservation(input, correlation, token);
        }, ct));
    api.MapGet("/build-projects/{projectId:guid}/opening-links/{commandId:guid}", (Guid projectId,
        Guid commandId, HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        return buildProjects.OpeningLink(projectId, commandId, ct);
    });
    api.MapPost("/build-projects/opening-links", (HttpContext c, CancellationToken ct) =>
        Save<ProjectOpeningLinkCommand>(c, buildProjects.SaveOpeningLink, ct));
    api.MapGet("/build-projects/{projectId:guid}/opening-stock", async (Guid projectId, int projectRevision,
        Guid catalogId, int catalogRevision, Guid? after, HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        var page = await buildProjects.OpeningStock(projectId, projectRevision, catalogId, catalogRevision, after, ct,
            c.Request.Headers["X-BrickVault-Project-Opening-Reservations"] == "1");
        OpeningProjectCustody.Check(c, page.Rows.Select(r => r.Position));
        return page;
    });
    api.MapGet("/build-projects/{projectId:guid}/material-costs", async (Guid projectId, int revision,
        int? saleMinor, string? saleCurrency, HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        var result = await buildProjects.MaterialCosts(projectId, revision, ct, saleMinor, saleCurrency);
        if (result.OpeningMaterials is not null && c.Request.Headers["X-BrickVault-Project-Opening-Reservations"] != "1")
            throw new Fault(426, "project_opening_upgrade_required", "Update Workbench to review the declared cost of reserved opening stock.");
        // Requesting a resale allocation also opts into source coverage on its receipts.
        if (saleMinor is null && c.Request.Headers["X-BrickVault-Project-Sources"] != "1" &&
            result.Receipts.Any(receipt => receipt.UntrackedMaterials))
            throw new Fault(426, "project_sources_upgrade_required", "Update Workbench to review untracked material costs.");
        if (c.Request.Headers["X-BrickVault-Project-Custody"] != "1")
            result = result with { Receipts = result.Receipts.Select(r => r with
            {
                Holds = r.Holds.Select(h => h.WithoutCustody()).ToArray()
            }).ToArray() };
        return result;
    });
    api.MapGet("/build-projects/{projectId:guid}/history", (Guid projectId, int through, int? before, HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        return buildProjects.History(projectId, through, before, ct);
    });
    api.MapGet("/build-projects/{projectId:guid}/color-changes", (Guid projectId, int through, int? before, HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        return buildProjects.ColorChanges(projectId, through, before, ct);
    });
    api.MapPost("/build-projects", (HttpContext c, CancellationToken ct) =>
        Save<BuildProjectCommand>(c, buildProjects.Save, ct, BuildProjectCommand.MaxRequestBodyBytes));
    var storage = new StorageRules(db);
    api.MapGet("/storage-rules", (HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        return storage.Snapshot(ct);
    });
    api.MapGet("/storage-rules/lock-history", async (HttpContext c, Guid locationId, int version, Guid? after,
        CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        var page = await storage.LockHistory(locationId, version, after, ct);
        if (page.Positions.Any(p => p.Origin == "project-output")) FinishedStock.Require(c);
        if (page.Positions.Any(p => p.Origin == "opening-project")) OpeningProjectCustody.Require(c);
        return page;
    });
    api.MapGet("/storage-rules/occupancy", (HttpContext c, Guid? locationId, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        return storage.Occupancy(locationId, ct);
    });
    api.MapGet("/storage-rules/check", (HttpContext c, Guid locationId, Guid catalogId, int catalogRevision,
        int quantity, int? reviewedCatalogRevision, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        return storage.Check(locationId, catalogId, catalogRevision, quantity, ct, reviewedCatalogRevision);
    });

    api.MapPost("/storage-rules/policy", async (HttpContext c, CancellationToken ct) =>
    {
        var input = await RequestBody<StoragePolicyCommand>(c, ct);
        var saved = await storage.Save(input, (Guid)c.Items[typeof(Guid)]!, ct);
        c.Response.Headers["X-Correlation-Id"] = saved.Correlation.ToString();
        return saved.Result;
    });

    api.MapPost("/storage-rules/bins", async (HttpContext c, CancellationToken ct) =>
    {
        var input = await RequestBody<StorageBinCommand>(c, ct);
        var saved = await storage.Save(input, (Guid)c.Items[typeof(Guid)]!, ct);
        c.Response.Headers["X-Correlation-Id"] = saved.Correlation.ToString();
        return saved.Result;
    });

    api.MapPost("/storage-rules/items", async (HttpContext c, CancellationToken ct) =>
    {
        var input = await RequestBody<StorageItemCommand>(c, ct);
        var saved = await storage.Save(input, (Guid)c.Items[typeof(Guid)]!, ct);
        c.Response.Headers["X-Correlation-Id"] = saved.Correlation.ToString();
        return saved.Result;
    });
    var binLocks = new BinLocks(db);
    api.MapGet("/bin-locks", (HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        return binLocks.Snapshot(ct);
    });
    api.MapPost("/bin-locks", async (HttpContext c, CancellationToken ct) =>
    {
        var input = await RequestBody<BinLockCommand>(c, ct);
        var saved = await binLocks.Save(input, (Guid)c.Items[typeof(Guid)]!, ct);
        c.Response.Headers["X-Correlation-Id"] = saved.Correlation.ToString();
        return saved.Result;
    });
    api.MapPost("/bin-locks/policy", async (HttpContext c, CancellationToken ct) =>
    {
        var input = await RequestBody<BinLockPolicyCommand>(c, ct);
        var saved = await binLocks.Save(input, (Guid)c.Items[typeof(Guid)]!, ct);
        c.Response.Headers["X-Correlation-Id"] = saved.Correlation.ToString();
        return saved.Result;
    });
    var visuals = new CatalogVisuals(db);
    api.MapGet("/catalog/visuals/colors", (HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        return visuals.Colors(ct);
    });
    api.MapGet("/catalog/visuals/image", (HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        var query = c.Request.Query;
        if (query.Count != 2 || query["catalogId"].Count != 1 || query["catalogRevision"].Count != 1 ||
            !Guid.TryParseExact(query["catalogId"][0], "D", out var id) ||
            !int.TryParse(query["catalogRevision"][0], System.Globalization.NumberStyles.None,
                System.Globalization.CultureInfo.InvariantCulture, out var revision)) throw Fault.Invalid();
        return visuals.ReadImage(id, revision, ct);
    });
    api.MapPost("/catalog/visuals/colors", async (HttpContext c, CancellationToken ct) =>
    {
        var input = await RequestBody<CatalogVisualColorCommand>(c, ct);
        var saved = await visuals.Save(input, (Guid)c.Items[typeof(Guid)]!, ct);
        c.Response.Headers["X-Correlation-Id"] = saved.Correlation.ToString();
        return saved.Result;
    });
    api.MapPost("/catalog/visuals/image", async (HttpContext c, CancellationToken ct) =>
    {
        var input = await RequestBody<CatalogVisualImageCommand>(c, ct, CatalogVisualImageCommand.BodyLimit);
        var saved = await visuals.Save(input, (Guid)c.Items[typeof(Guid)]!, ct);
        c.Response.Headers["X-Correlation-Id"] = saved.Correlation.ToString();
        return saved.Result;
    });
    api.MapPost("/locations", (HttpContext c, CancellationToken ct) => Save<LocationCommand>(c, references.Save, ct));
    api.MapGet("/locations/registry", (Guid? after, int? limit, bool? capacity, CancellationToken ct) =>
        locationRegistry.List(after, limit ?? 25, ct, capacity == true));
    api.MapGet("/locations/lookup", (string label, bool? capacity, CancellationToken ct) => locationRegistry.Lookup(label, ct, capacity == true));
    api.MapGet("/locations/{locationId:guid}/registry",
        (Guid locationId, string? labelAfter, int? labelLimit, Guid? eventAfter, int? eventLimit, bool? capacity, CancellationToken ct) =>
            locationRegistry.Detail(locationId, labelAfter, labelLimit ?? 25, eventAfter, eventLimit ?? 25, ct, capacity == true));
    api.MapGet("/locations/{locationId:guid}/registry/receipts",
        (Guid locationId, Guid? eventId, Guid? commandId, CancellationToken ct) =>
            locationRegistry.Evidence(locationId, eventId, commandId, ct));
    api.MapGet("/locations/{locationId:guid}/capacity", (Guid locationId, Guid? after, int? limit, CancellationToken ct) =>
        capacities.Snapshot(locationId, after, limit ?? 25, ct));
    api.MapGet("/locations/{locationId:guid}/capacity/receipts",
        (Guid locationId, Guid? eventId, Guid? commandId, CancellationToken ct) => capacities.Evidence(locationId, eventId, commandId, ct));
    api.MapPost("/locations/capacities", (HttpContext c, CancellationToken ct) =>
        Save<LocationCapacityCommand>(c, capacities.Save, ct));
    api.MapPost("/locations/labels", (HttpContext c, CancellationToken ct) =>
        Save<LocationLabelCommand>(c, locationRegistry.Save, ct));
    api.MapPost("/locations/archives", (HttpContext c, CancellationToken ct) =>
        Save<LocationArchiveCommand>(c, locationRegistry.Archive, ct));
    api.MapGet("/marketplace/observations", (Guid? before, int? limit, CancellationToken ct) =>
        observations.Page(before, limit ?? 20, ct));
    api.MapGet("/marketplace/observations/{sweepId:guid}", (Guid sweepId, CancellationToken ct) =>
        observations.Detail(sweepId, ct));
    api.MapGet("/marketplace/order-discovery", (string? before, int? limit, string? contents, CancellationToken ct) =>
        orderDiscovery.Page(before, limit ?? 20, contents, ct));
    api.MapGet("/marketplace/admission", admission.Usage);
    api.MapGet("/marketplace/inventory-reconciliation", (Guid? before, int? limit, CancellationToken ct) =>
        inventoryReconciliation.Page(before, limit ?? 20, ct));
    api.MapGet("/marketplace/inventory-reconciliation/{id:guid}", (Guid id, string? after, int? limit, CancellationToken ct) =>
        inventoryReconciliation.Detail(id, after, limit ?? 50, ct));
    api.MapPost("/marketplace/inventory-reconciliation", (HttpContext c, CancellationToken ct) =>
    {
        AllowBody(c, 1024);
        return inventoryReconciliation.Request(c, ct);
    });
    api.MapGet("/marketplace/orders/{orderId}/revisions", (string orderId, int? revision, CancellationToken ct) =>
        orderRevisions.Get(orderId, revision, ct));
    api.MapGet("/marketplace/lot-ownership/orders", (string inventoryId, string? before, HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        return lotOwnership.InventoryOrders(inventoryId, before, ct);
    });
    api.MapGet("/marketplace/lot-ownership", (string inventoryId, Guid? offerId, CancellationToken ct) =>
        lotOwnership.Get(inventoryId, offerId, ct));
    api.MapGet("/marketplace/lot-readback", (Guid? sweepId, string? after, int? limit, CancellationToken ct) =>
        lotOwnership.Readback(sweepId, after, limit ?? 25, ct));
    var publicationReads = api.MapGroup("/marketplace/publication");
    publicationReads.AddEndpointFilter(async (context, next) =>
    {
        var request = context.HttpContext;
        if (request.Request.Headers.ContainsKey("X-Workspace-Id"))
            ((Session)request.Items[typeof(Session)]!).RequireWorkspace(request.Request.Headers);
        return await next(context);
    });
    publicationReads.MapGet("", (Guid? offerId, Guid? before, int? limit, CancellationToken ct) =>
        publication.Page(offerId, before, limit ?? 100, ct));
    publicationReads.MapGet("/preview", (Guid offerId, CancellationToken ct) => publication.Preview(offerId, ct));
    publicationReads.MapGet("/{intentId:guid}", (Guid intentId, CancellationToken ct) => publication.Get(intentId, ct));
    api.MapGet("/marketplace/publication/commands/{commandId:guid}", (Guid commandId, HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        return publication.CommandReceipt(commandId, ct);
    });
    api.MapGet("/marketplace/publication/issuer-closures", (HttpContext c, CancellationToken ct) =>
    {
        var session = (Session)c.Items[typeof(Session)]!;
        session.RequireWorkspace(c.Request.Headers);
        return publication.RecentIssuerClosures(session, ct);
    });
    api.MapGet("/marketplace/publication/issuer-closures/{id:guid}", (Guid id, HttpContext c, CancellationToken ct) =>
    {
        var session = (Session)c.Items[typeof(Session)]!;
        session.RequireWorkspace(c.Request.Headers);
        return publication.IssuerClosure(id, session, ct);
    });
    api.MapPost("/marketplace/publication/issuer-closures/{id:guid}", async (Guid id, HttpContext c, CancellationToken ct) =>
        await publication.CloseIssuer(id, (Session)c.Items[typeof(Session)]!,
            await RequestBody<PublicationIssuerClosureCommand>(c, ct), ct));
    api.MapPost("/marketplace/publication/intents", async (HttpContext c, CancellationToken ct) =>
        await publication.Save(await RequestBody<PublicationIntentCommand>(c, ct), ct));
    api.MapPost("/marketplace/publication/{intentId:guid}/resolve", async (Guid intentId, HttpContext c, CancellationToken ct) =>
        await publication.Resolve(intentId, await RequestBody<PublicationResolutionCommand>(c, ct), ct));
    api.MapGet("/marketplace/orders/{orderId}/revisions/{revision:int}/lot-ownership", (string orderId, int revision, CancellationToken ct) =>
        lotOwnership.GetOrder(orderId, revision, ct));
    api.MapPost("/marketplace/lot-ownership/bind", (HttpContext c, CancellationToken ct) => Save<BindSimLotCommand>(c, lotOwnership.Bind, ct));
    api.MapPost("/marketplace/lot-ownership/retire", (HttpContext c, CancellationToken ct) => Save<RetireSimLotCommand>(c, lotOwnership.Retire, ct));
    api.MapPost("/marketplace/lot-ownership/resolve", (HttpContext c, CancellationToken ct) => Save<ResolveSimOrderLotCommand>(c, lotOwnership.Resolve, ct));
    api.MapGet("/marketplace/orders/{orderId}/customer-demand", (string orderId, HttpContext c, CancellationToken ct) =>
        customerDemand.Get(orderId, ct, c.Request.Headers["X-BrickVault-Project-Holds"] == "1",
            FinishedFulfillmentSource.Version(c, FinishedBuyer.Header)));
    api.MapPost("/marketplace/customer-demand/release-hold", (HttpContext c, CancellationToken ct) => Save<ReleaseCustomerDemandHoldCommand>(c, customerDemand.ReleaseHold, ct));
    api.MapGet("/receiving", (HttpContext c, CancellationToken ct) =>
        receiving.LegacySnapshot(ct, ReceiptPrecision.Negotiate(c))).WithSetDetails().WithOfferPrices();
    api.MapGet("/receiving/offers/{offerId:guid}/target-preview", offerTargets.Get);
    api.MapGet("/receiving/current", async (HttpContext c, CancellationToken ct) =>
        c.Request.Query["losses"] == "true"
            ? (object)await receiving.LossSnapshot(ct, c.Request.Query["quarantine"] == "true", c.Request.Query["recoveries"] == "true",
                c.Request.Query["partOuts"] == "true", PooledOffers.Supported(c.Request, receiving: true), PurchaseInvoices.Negotiate(c),
                PurchaseInvoices.NegotiateAllocation(c), ReceiptPrecision.Negotiate(c))
            : await receiving.CurrentSnapshot(c.Request.Query["holds"] == "true", ct, ReceiptPrecision.Negotiate(c)))
        .WithSetDetails().WithPoolProof(receiving: true).WithOfferPrices().WithFulfillmentStock();
    api.MapGet("/receiving/bins/{locationId:guid}/positions/{positionId:guid}/holds",
        (Guid locationId, Guid positionId, Guid? after, int? limit, Guid? commandId, bool? quarantine, bool? buyerDemand, bool? projectHolds, bool? projectCustody, CancellationToken ct) =>
            holds.Snapshot(locationId, positionId, after, limit ?? 25, ct, commandId, quarantine == true, buyerDemand == true, projectHolds == true, projectCustody == true));
    api.MapGet("/receiving/bins/{locationId:guid}/positions/{positionId:guid}/holds/{holdId:guid}/releases",
        (Guid locationId, Guid positionId, Guid holdId, Guid? after, int? limit, Guid? commandId, CancellationToken ct) =>
            holds.Releases(locationId, positionId, holdId, after, limit ?? 25, ct, commandId));
    api.MapPost("/receiving/holds", (HttpContext c, CancellationToken ct) => Save<StockHoldCommand>(c, holds.Save, ct));
    api.MapPost("/receiving/holds/release", (HttpContext c, CancellationToken ct) => Save<StockHoldReleaseCommand>(c, holds.Save, ct));
    api.MapGet("/receiving/bins/{locationId:guid}/positions/{positionId:guid}/shortages/{caseId:guid}/adjustment-review",
        (Guid locationId, Guid positionId, Guid caseId, string? after, int? limit, bool? quarantine, bool? draftEligibility,
            bool? projectCustody, HttpContext c, CancellationToken ct) =>
        {
            if (projectCustody == true) ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
            return adjustmentReviews.Read(locationId, positionId, caseId, after, limit ?? 25, ct,
                quarantine == true, draftEligibility == true, projectCustody == true);
        }).WithOfferPrices().WithBuyerStock();
    api.MapGet("/receiving/bins/{locationId:guid}/counts",
        (Guid locationId, Guid? positionId, Guid? after, int? limit, Guid? observationId, Guid? commandId, bool? closures,
            CancellationToken ct) => counts.Snapshot(locationId, ct, positionId, after, limit ?? 25, observationId, commandId, closures == true));
    api.MapPost("/receiving/shortage-closures", (HttpContext c, CancellationToken ct) =>
        Save<StockShortageClosureCommand>(c, closeShortages.Save, ct));
    api.MapGet("/receiving/bins/{locationId:guid}/positions/{positionId:guid}/shortages/{caseId:guid}/closure",
        (Guid locationId, Guid positionId, Guid caseId, Guid? commandId, CancellationToken ct) =>
            closeShortages.Read(locationId, positionId, caseId, commandId, ct));
    api.MapPost("/receiving/counts", (HttpContext c, CancellationToken ct) => Save<StockCountCommand>(c, counts.Save, ct));
    api.MapPost("/receiving/stock-losses", (HttpContext c, CancellationToken ct) =>
        Save<StockLossCommand>(c, stockLosses.Save, ct, TransferCommand.MaxRequestBodyBytes));
    api.MapGet("/receiving/bins/{locationId:guid}/positions/{positionId:guid}/posted-loss",
        (Guid locationId, Guid positionId, Guid? caseId, Guid? observationId, Guid? postingId, Guid? commandId,
            string? after, int? limit, bool? quarantine, string? quarantineAfter, int? quarantineLimit, bool? recoveries, bool? partOuts, CancellationToken ct) =>
            stockLosses.Read(locationId, positionId, caseId, observationId, postingId, commandId, after, limit ?? 25, ct,
                quarantine == true, quarantineAfter, quarantineLimit ?? 25, recoveries == true, partOuts == true)).WithOfferPrices().WithBuyerStock();
    api.MapPost("/receiving/part-outs", (HttpContext c, CancellationToken ct) =>
        Save<StockPartOutCommand>(c, stockPartOuts.Save, ct, TransferCommand.MaxRequestBodyBytes));
    api.MapPost("/receiving/part-out/bins", async (HttpContext c, CancellationToken ct) =>
        await stockPartOuts.SuggestBins(await RequestBody<StockPartOutBinRequest>(c, ct, StockPartOutBinRequest.MaxRequestBodyBytes), ct));
    api.MapGet("/inventory/positions/{positionId:guid}/part-out-review",
        (Guid positionId, int? quantity, Guid? after, int? limit, HttpContext c, CancellationToken ct) =>
            stockPartOuts.Review(positionId, quantity ?? 1, after, limit ?? 25, ct,
                ReceiptPrecision.Negotiate(c), StockPartOuts.NegotiateSetCost(c))).WithSetDetails().WithBuyerStock();
    api.MapGet("/inventory/positions/{positionId:guid}/part-out-receipt",
        (Guid positionId, Guid? partOutId, Guid? commandId, string? outputAfter, int? outputLimit, string? residualAfter,
            int? residualLimit, HttpContext c, CancellationToken ct) =>
            stockPartOuts.Evidence(positionId, partOutId, commandId, outputAfter, outputLimit ?? 25, residualAfter, residualLimit ?? 25, ct,
                ReceiptPrecision.Negotiate(c))).WithSetDetails();
    api.MapPost("/receiving/stock-loss-recoveries", (HttpContext c, CancellationToken ct) =>
        Save<StockLossRecoveryCommand>(c, recoverLoss.Save, ct, TransferCommand.MaxRequestBodyBytes));
    api.MapGet("/receiving/bins/{locationId:guid}/positions/{positionId:guid}/posted-loss/{postingId:guid}/recovery-review",
        (Guid locationId, Guid positionId, Guid postingId, string? after, int? limit, Guid? historyAfter, int? historyLimit, CancellationToken ct) =>
            recoverLoss.Review(locationId, positionId, postingId, after, limit ?? 25, historyAfter, historyLimit ?? 25, ct)).WithSetDetails();
    api.MapGet("/receiving/bins/{locationId:guid}/positions/{positionId:guid}/posted-loss/{postingId:guid}/recovery-receipt",
        (Guid locationId, Guid positionId, Guid postingId, Guid? recoveryId, Guid? commandId, string? after, int? limit, CancellationToken ct) =>
            recoverLoss.Evidence(locationId, positionId, postingId, recoveryId, commandId, after, limit ?? 25, ct)).WithSetDetails();
    api.MapGet("/inventory/opening-positions/{positionId:guid}/counts",
        async (Guid positionId, int? before, Guid? commandId, HttpContext c, CancellationToken ct) =>
        {
            ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
            var page = await openingCounts.Read(positionId, before, commandId, ct);
            OpeningProjectCustody.Check(c, [page.Position]);
            return page;
        });
    api.MapPost("/inventory/opening-counts", (HttpContext c, CancellationToken ct) =>
        Save<OpeningCountCommand>(c, openingCounts.Save, ct));
    api.MapGet("/inventory/positions", async (string? q, string? itemType, Guid? locationId, Guid? positionId, Guid? after, int? limit,
        bool? quarantine, bool? opening, bool? finishedReview, bool? finishedExceptions, HttpContext c, CancellationToken ct) =>
    {
        if (opening == true || finishedReview == true || finishedExceptions == true) ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        if (finishedReview == true && finishedExceptions == true) throw new Fault(400, "invalid_stock_search", "Choose one finished-item search scope.");
        if (finishedExceptions == true) FinishedDispositions.Require(c);
        if (finishedReview == true || finishedExceptions == true)
        {
            FinishedStock.Require(c);
            FinishedInspectionStatus.Require(c);
        }
        c.Response.Headers[FinishedDrafts.Header] = "1";
        var page = await inventory.Search(q, itemType, locationId, positionId, after, limit ?? 25, ct,
            quarantine == true, opening == true, finishedReview == true, finishedExceptions == true);
        if (page.Opening?.MatchingProjectPositions > 0) OpeningProjectCustody.Require(c);
        OpeningProjectCustody.Check(c, page.Opening?.Rows);
        if (page.Finished is not null) FinishedStock.Require(c, page.Finished.Rows);
        if (page.Finished?.MatchingLost > 0) FinishedDispositions.Require(c);
        return page;
    }).WithSetDetails();
    api.MapGet("/inventory/positions/{positionId:guid}/movements", (Guid positionId, Guid? after, int? limit, CancellationToken ct) =>
        inventory.History(positionId, after, limit ?? 25, ct));
    api.MapGet("/inventory/positions/{positionId:guid}/timeline",
        (HttpContext c, Guid positionId, string? after, int? limit, bool? withdrawals, bool? quarantine, bool? closures, bool? recoveries, bool? partOuts, string? buyerAfter, CancellationToken ct) =>
            positionTimelines.Read(positionId, after, limit ?? 25, ct, withdrawals == true, quarantine == true, closures == true, recoveries == true, partOuts == true,
                BuyerStockProjection.Supported(c.Request), buyerAfter, FinishedStock.Supported(c))).WithSetDetails().WithFulfillmentStock();
    api.MapGet("/inventory/receipt-lots/{deliveryId:guid}",
        (Guid deliveryId, string? positionAfter, string? eventAfter, int? positionLimit, int? eventLimit,
            bool? withdrawals, bool? quarantine, bool? closures, bool? recoveries, bool? partOuts, bool? buyerDemand, HttpContext c, CancellationToken ct) =>
            receiptLots.Read(deliveryId, positionAfter, eventAfter, positionLimit ?? 25, eventLimit ?? 25, ct,
                withdrawals == true, quarantine == true, closures == true, recoveries == true, partOuts == true, buyerDemand == true,
                ReceiptPrecision.Negotiate(c), FinishedStock.Supported(c))).WithSetDetails().WithFulfillmentStock();
    api.MapGet("/inventory/positions/{positionId:guid}/quarantine",
        (Guid positionId, Guid? after, int? limit, bool? lossAttribution, bool? recoveries, bool? partOuts, CancellationToken ct) =>
            quarantines.Snapshot(positionId, after, limit ?? 25, ct, lossAttribution == true, recoveries == true, partOuts == true)).WithSetDetails().WithBuyerStock();
    api.MapGet("/inventory/positions/{positionId:guid}/quarantine/receipts",
        (Guid positionId, Guid? receiptId, Guid? commandId, bool? recoveries, bool? partOuts, CancellationToken ct) =>
            quarantines.Evidence(positionId, receiptId, commandId, ct, recoveries == true, partOuts == true));
    api.MapPost("/inventory/quarantines", (HttpContext c, CancellationToken ct) => Save<StockQuarantineCommand>(c, quarantines.Save, ct));
    api.MapPost("/inventory/quarantine-releases", (HttpContext c, CancellationToken ct) => Save<StockQuarantineReleaseCommand>(c, quarantines.Save, ct));
    api.MapGet("/receiving/bins/{locationId:guid}", async (Guid locationId, bool? quarantine, bool? opening, HttpContext c, CancellationToken ct) =>
    {
        if (opening == true) ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        c.Response.Headers[FinishedDrafts.Header] = "1";
        var page = await bins.Snapshot(locationId, ct, quarantine == true, opening == true);
        OpeningProjectCustody.Check(c, page.OpeningInventory);
        if (page.FinishedInventory is not null) FinishedStock.Require(c, page.FinishedInventory);
        return page;
    }).WithSetDetails();
    api.MapGet("/inventory/positions/{positionId:guid}/draft-backing", (HttpContext c, Guid positionId, string? after, int? limit, bool? quarantine, CancellationToken ct) =>
        draftBacking.Snapshot(positionId, after, limit ?? 25, ct, quarantine == true, PooledOffers.Supported(c.Request))).WithSetDetails().WithPoolProof().WithOfferPrices().WithBuyerStock();
    api.MapGet("/inventory/positions/{positionId:guid}/draft-backing/{offerId:guid}/history",
        (HttpContext c, Guid positionId, Guid offerId, string? after, int? limit, bool? quarantine, string? buyerAfter, CancellationToken ct) =>
            draftBacking.History(positionId, offerId, after, limit ?? 25, ct, quarantine == true, PooledOffers.Supported(c.Request),
                BuyerStockProjection.Supported(c.Request), buyerAfter)).WithSetDetails().WithPoolProof().WithOfferPrices().WithBuyerStock();
    api.MapGet("/inventory/positions/{positionId:guid}/draft-backing/receipts",
        (HttpContext c, Guid positionId, Guid? receiptId, Guid? commandId, CancellationToken ct) =>
            draftBacking.Evidence(positionId, receiptId, commandId, ct, PooledOffers.Supported(c.Request))).WithSetDetails().WithPoolProof().WithOfferPrices();
    api.MapPost("/inventory/draft-backing-withdrawals", (HttpContext c, CancellationToken ct) =>
        Save<DraftBackingWithdrawalCommand>(c, draftBacking.Save, ct));
    api.MapGet("/receiving/bins/{locationId:guid}/movements",
        async (Guid locationId, bool? quarantine, bool? opening, HttpContext c, CancellationToken ct) =>
        {
            if (opening == true) ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
            c.Response.Headers[FinishedDrafts.Header] = "1";
            var page = await bins.Movements(locationId, ct, quarantine == true, opening == true);
            OpeningProjectCustody.Check(c, page.OpeningInventory);
            if (page.FinishedInventory is not null) FinishedStock.Require(c, page.FinishedInventory);
            return page;
        }).WithSetDetails().WithOfferPrices();
    api.MapPost("/receiving/transfers", (HttpContext c, CancellationToken ct) =>
        Save<TransferCommand>(c, transfers.Save, ct, TransferCommand.MaxRequestBodyBytes));
    api.MapPost("/receiving/purchases", (HttpContext c, CancellationToken ct) => Save<PurchaseCommand>(c,
        (request, correlation, token) => receiving.Save(request, correlation, token, OfferPriceScale.Supported(c.Request.Headers)), ct));
    api.MapPost("/receiving/invoice-components", (HttpContext c, CancellationToken ct) => Save<InvoiceComponentCommand>(c,
        (request, correlation, token) => receiving.Save(request, correlation, token, OfferPriceScale.Supported(c.Request.Headers)), ct));
    api.MapPost("/receiving/deliveries", (HttpContext c, CancellationToken ct) => Save<DeliveryCommand>(c,
        (request, correlation, token) => receiving.Save(request, correlation, token, OfferPriceScale.Supported(c.Request.Headers),
            intakeStations, ((Session)c.Items[typeof(Session)]!).WorkspaceId), ct));
    var intakeReceives = api.MapGroup("/receiving/intake").AddEndpointFilter(async (context, next) =>
    {
        var request = context.HttpContext;
        ((Session)request.Items[typeof(Session)]!).RequireWorkspace(request.Request.Headers);
        return await next(context);
    });
    intakeReceives.MapGet("/weights/{catalogId:guid}", (Guid catalogId, CancellationToken ct) => intakeReceipts.ReadWeight(catalogId, ct));
    intakeReceives.MapGet("/figures", (CancellationToken ct) => receiving.AwaitingParts(ct));
    intakeReceives.MapPost("/figures", async (HttpContext c, CancellationToken ct) =>
    {
        var input = await RequestBody<FigureBagCommand>(c,ct,65536);
        var saved = await receiving.SaveFigureBag(input,(Guid)c.Items[typeof(Guid)]!,OfferPriceScale.Supported(c.Request.Headers),
            intakeStations,((Session)c.Items[typeof(Session)]!).WorkspaceId,ct);
        c.Response.Headers["X-Correlation-Id"] = saved.CorrelationId.ToString();
        return saved;
    });
    intakeReceives.MapPost("/figures/complete", async (HttpContext c, CancellationToken ct) =>
    {
        var input = await RequestBody<FigureRepairCommand>(c,ct,2097152);
        var saved = await receiving.FinishFigure(input,(Guid)c.Items[typeof(Guid)]!,OfferPriceScale.Supported(c.Request.Headers),ct);
        c.Response.Headers["X-Correlation-Id"] = saved.CorrelationId.ToString();
        return saved;
    });
    intakeReceives.MapPost("/add-part", async (HttpContext c, CancellationToken ct) =>
    {
        var request = await RequestBody<AddPartCommand>(c, ct, 65536);
        var saved = await receiving.SaveAddPart(request, (Guid)c.Items[typeof(Guid)]!, OfferPriceScale.Supported(c.Request.Headers),
            intakeStations, ((Session)c.Items[typeof(Session)]!).WorkspaceId, ct);
        c.Response.Headers["X-Correlation-Id"] = saved.CorrelationId.ToString();
        return saved;
    });
    intakeReceives.MapGet("/add-part/{commandId:guid}", (Guid commandId, CancellationToken ct) => receiving.AddPartReceiptFor(commandId, ct));
    intakeReceives.MapGet("/add-part/bins", (Guid catalogId, int catalogRevision, int quantity, int? limit, bool? includeFit, Guid? excludeLocationId, CancellationToken ct) =>
        receiving.SuggestAddPartBins(catalogId, catalogRevision, quantity, limit ?? 10, ct, includeFit == true, excludeLocationId));
    var pricing = new Pricing(db);
    intakeReceives.MapGet("/add-part/price-guide", (Guid catalogId, int catalogRevision, string currency, CancellationToken ct) =>
        pricing.AddPartGuide(catalogId, catalogRevision, currency, ct));
    intakeReceives.MapPost("/weights", (HttpContext c, CancellationToken ct) => Save<IntakeWeightCommand>(c, intakeReceipts.SaveWeight, ct));
    intakeReceives.MapGet("/receipts/{deliveryId:guid}", (Guid deliveryId, CancellationToken ct) => intakeReceipts.ReadReceipt(deliveryId, ct));
    intakeReceives.MapPost("/receipts/{deliveryId:guid}/label", async (Guid deliveryId, HttpContext c, CancellationToken ct) =>
        await intakeReceipts.ResumeLabel(intakeStations, deliveryId, await RequestBody<IntakeLabelResume>(c, ct), (Guid)c.Items[typeof(Guid)]!, ct));
    intakeReceives.MapPost("/receipts/{deliveryId:guid}/label-reassignment", async (Guid deliveryId, HttpContext c, CancellationToken ct) =>
        await intakeReceipts.ReassignLabel(intakeStations, deliveryId, await RequestBody<IntakeLabelReassignment>(c, ct), ct));
    api.MapPost("/receiving/putaway", (HttpContext c, CancellationToken ct) => Save<PutawayCommand>(c, receiving.Save, ct));
    api.MapPost("/receiving/offers", (HttpContext c, CancellationToken ct) => Save<OfferCommand>(c,
        (request, correlation, token) => receiving.Save(request, correlation, token, OfferPriceScale.Supported(c.Request.Headers)), ct));
    api.MapPost("/receiving/pooled-offers", (HttpContext c, CancellationToken ct) => Save<PooledOfferCommand>(c,
        (request, correlation, token) => receiving.Save(request, correlation, token, OfferPriceScale.Supported(c.Request.Headers)), ct));
    api.MapPost("/receiving/pooled-offers/{commandId:guid}/confirmation", (Guid commandId, HttpContext c, CancellationToken ct) =>
        PooledOfferConfirmation.Settle(db, commandId, c, ct));
    api.MapPost("/inventory/set-inspections", (HttpContext c,CancellationToken ct) =>
        Save<SetInspectionCommand>(c,setInspections.Save,ct));
    api.MapGet("/inventory/positions/{positionId:guid}/set-contents", (Guid positionId,CancellationToken ct) =>
        setInspections.Review(positionId,ct)).WithSetDetails();
    api.MapGet("/inventory/positions/{positionId:guid}/set-inspection-receipt",
        (Guid positionId,Guid? inspectionId,Guid? commandId,CancellationToken ct) =>
            setInspections.Evidence(positionId,inspectionId,commandId,ct)).WithSetDetails();
    var recount = api.MapGroup("/inventory/recounts");
    recount.MapPost("/previews", async (HttpContext c, CancellationToken ct) =>
    {
        ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
        AllowBody(c, 1024 * 1024);
        if (!c.Request.HasJsonContentType()) throw new Fault(415, "json_required", "Use the application/json content type.");
        var request = await c.Request.ReadFromJsonAsync<RecountPreviewRequest>(Wire.Json, ct) ?? throw new Fault(400, "invalid_recount", "Choose a recount scope.");
        return await recounts.Freeze(request, ct);
    });
    static void CheckRecountWorkspace(HttpContext c, bool hasOpening)
    {
        if (hasOpening || c.Request.Headers.ContainsKey("X-Workspace-Id"))
            ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
    }
    recount.MapGet("/previews/{id:guid}", async (HttpContext c, Guid id, Guid? after, int? limit, CancellationToken ct) =>
    {
        var page = await recounts.Preview(id, after, limit ?? 25, ct);
        CheckRecountWorkspace(c, page.Rows.Any(row => row.Opening is not null));
        return page;
    });
    recount.MapPost("/batches", (HttpContext c, CancellationToken ct) => Save<RecountCommand>(c, recounts.Confirm, ct));
    recount.MapGet("/batches/{id:guid}", async (HttpContext c, Guid id, Guid? after, int? limit, CancellationToken ct) =>
    {
        var page = await recounts.Batch(id, after, limit ?? 25, ct);
        CheckRecountWorkspace(c, page.Rows.Any(row => row.Target.Opening is not null));
        return page;
    });
    recount.MapGet("/batches", async (HttpContext c, Guid? after, int? limit, CancellationToken ct) =>
    {
        var page = await recounts.Batches(after, limit ?? 25, ct);
        CheckRecountWorkspace(c, false);
        return page;
    });
    recount.MapGet("/queue", async (HttpContext c, Guid? after, int? limit, CancellationToken ct) =>
    {
        var page = await recounts.Queue(after, limit ?? 25, ct);
        CheckRecountWorkspace(c, page.Rows.Any(row => row.Target.Opening is not null));
        return page;
    });
    api.MapGet("/diagnostics", async (CancellationToken ct) =>
    {
        await using var conn = await db.OpenConnectionAsync(ct);
        return await Worker.Health(conn, null, ct);
    });
    api.MapGet("/diagnostics/{correlationId:guid}", async (Guid correlationId, HttpContext c, CancellationToken ct) =>
    {
        var supportsContents = SetContentsContract.Negotiate(c);
        var supportsInvoices = PurchaseInvoices.Negotiate(c);
        var diagnostic = await references.Diagnostic(correlationId, ct);
        if (!supportsContents && diagnostic.Kind is "set-inspection" or PooledOfferConfirmation.Unapplied) throw SetContentsContract.Upgrade();
        if (!supportsInvoices && diagnostic.Kind == "invoice-component") throw PurchaseInvoices.Upgrade();
        return diagnostic;
    });
    PricingRoutes.Map(api, pricing);
    FinancialRoutes.Map(api, new FinancialReports(db),
        (context, write, ct) => Save(context, write, ct), (context, write, ct) => Save(context, write, ct),
        (context, write, ct) => Save(context, write, ct));
    var managementExports = new ManagementExports(db);
    api.MapGet("/financial-exports/{scope}", (string scope, Guid? workspaceId, DateOnly? from, DateOnly? through,
        HttpContext http, CancellationToken ct) =>
    {
        var session = (Session)http.Items[typeof(Session)]!;
        if (workspaceId != session.WorkspaceId)
            throw new Fault(409,"workspace_mismatch","Open the export from its original workspace.");
        if (http.Request.Headers.ContainsKey("X-Workspace-Id")) session.RequireWorkspace(http.Request.Headers);
        foreach (var field in http.Request.Query)
            if (field.Value.Count != 1 || field.Key is not ("workspaceId" or "from" or "through"))
                throw new Fault(400,"invalid_export_scope","Use the export controls to select the scope and dates.");
        return managementExports.Download(scope,from,through,ct);
    });
    api.MapGet("/export", async (HttpContext c, CancellationToken ct) =>
    {
        if (c.Request.Query.Count != 1 || c.Request.Query["scope"].Count != 1 || c.Request.Query["scope"][0] != "reference")
            throw new Fault(400, "invalid_scope", "Select the reference export scope.");
        c.Response.Headers.ContentDisposition = "attachment; filename=brickvault-reference.json";
        return await references.Export(ct);
    });
    api.MapGet("/contract", () => Results.Stream(
        Assembly.GetExecutingAssembly().GetManifestResourceStream("BrickVault.Api.openapi.v1.json")!, "application/json"));
    app.Map("/api/{**path}", () => { throw new Fault(404, "unknown_endpoint", "This API endpoint is unavailable."); });
    app.UseDefaultFiles();
    app.UseStaticFiles();
    await app.RunAsync();
    return 0;
}
catch (OperationCanceledException) { return args.FirstOrDefault() is "worker" or "serve" ? 0 : 1; }
catch (Exception e)
{
    // Keep provider details, file paths and environment values out of process logs.
    var code = e switch
    {
        StartupFault safe => safe.Code,
        PostgresException pg => $"database_{pg.SqlState}",
        NpgsqlException => "database_unavailable",
        _ => "incompatible_configuration_or_schema"
    };
    Console.Error.WriteLine($"foundation_startup {code}");
    return 1;
}

static bool PositiveNumber(string text, int min, int max, out int value) => int.TryParse(text,
    System.Globalization.NumberStyles.None, System.Globalization.CultureInfo.InvariantCulture, out value) && value >= min && value <= max;

static void AllowBody(HttpContext c, int limit)
{
    if (c.Request.ContentLength > limit)
        throw new BadHttpRequestException("Request body too large.", StatusCodes.Status413PayloadTooLarge);
    var size = c.Features.Get<IHttpMaxRequestBodySizeFeature>() ??
        throw new InvalidOperationException("The server does not expose a request body limit.");
    size.MaxRequestBodySize = limit;
}

static async Task<T> RequestBody<T>(HttpContext c, CancellationToken ct, int? bodyLimit = null) where T : class
{
    ((Session)c.Items[typeof(Session)]!).RequireWorkspace(c.Request.Headers);
    if (bodyLimit is int limit) AllowBody(c, limit);
    if (!c.Request.HasJsonContentType()) throw new Fault(415, "json_required", "Use the application/json content type.");
    return await c.Request.ReadFromJsonAsync<T>(Wire.Json, ct) ?? throw Fault.Invalid();
}

static async Task<Receipt> Save<T>(HttpContext c, Func<T, Guid, CancellationToken, Task<Receipt>> write,
    CancellationToken ct, int? bodyLimit = null) where T : class
{
    var request = await RequestBody<T>(c, ct, bodyLimit);
    var receipt = await write(request, (Guid)c.Items[typeof(Guid)]!, ct);
    c.Response.Headers["X-Correlation-Id"] = receipt.CorrelationId.ToString();
    return receipt;
}
