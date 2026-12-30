using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Npgsql;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed class BuildProjectTests
{
    [Fact]
    public void ProjectCommandsValidateMetadataAndEachDistinctLine()
    {
        var valid = Project(new BuildProjectLineInput(Guid.NewGuid(), 1, 2));
        valid.Validate();
        foreach (var invalid in new[]
        {
            valid with { Id = Guid.Empty }, valid with { ExpectedRevision = int.MaxValue },
            valid with { Name = " Leading space" }, valid with { Name = new string('x', 121) },
            valid with { Notes = "Contains\na control character" }, valid with { Priority = 0 },
            valid with { Lines = [] }, valid with { Lines = [null!] },
            valid with { Lines = [valid.Lines[0], valid.Lines[0] with { CatalogRevision = 2 }] },
            valid with { Lines = [valid.Lines[0] with { CatalogId = Guid.Empty }] },
            valid with { Lines = [valid.Lines[0] with { CatalogRevision = 0 }] },
            valid with { Lines = [valid.Lines[0] with { Quantity = 1_000_001 }] },
            valid with { Lines = Enumerable.Range(0, 501).Select(_ => new BuildProjectLineInput(Guid.NewGuid(), 1, 1)).ToArray() }
        })
        {
            var error = Assert.Throws<Fault>(invalid.Validate);
            Assert.Equal((400, "invalid_reference"), (error.Status, error.Code));
        }
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task HighestPriorityComesFirstAndOldReceiptsRemainRecoverableWithoutNewOutOfRangeEdits()
    {
        var token = TestContext.Current.CancellationToken;
        await using var db = IsolatedDatabase();
        var item = await new References(db).Save(Catalog("Fictional bridge"), Guid.NewGuid(), token);
        var projects = new BuildProjects(db);
        Task<Receipt> Save(BuildProjectCommand command) => projects.Save(command, Guid.NewGuid(), token);
        var line = new BuildProjectLineInput(item.EntityId, item.Revision, 2);
        var low = Project(line) with { Priority = 1 };
        var high = Project(line) with { Priority = 10 };
        var invalid = Project(line) with { Priority = 11 };
        var error = await Assert.ThrowsAsync<Fault>(() => Save(invalid));
        Assert.Equal((400, "invalid_reference"), (error.Status, error.Code));
        await Save(low);
        await Save(high);

        // Reproduce an earlier schema 60 save and lost reply using the original journal format.
        var prior = Project(line) with { Priority = 50 };
        var receipt = new Receipt(prior.CommandId, prior.Id, 1, "build-project", Guid.NewGuid());
        var digest = SHA256.HashData(Encoding.UTF8.GetBytes("build-project\n" + JsonSerializer.Serialize(prior, Wire.Json)));
        await using (var connection = await db.OpenConnectionAsync(token))
        await using (var tx = await connection.BeginTransactionAsync(token))
        {
            await CommandJournal.Append(connection, tx, receipt, digest, null, token);
            await using var insert = Database.Query(connection, tx, """
                INSERT INTO brickvault.build_project_revisions(project_id,revision,command_id,name,priority,notes,archived,lines)
                VALUES ($1,1,$2,$3,$4,$5,false,$6::jsonb)
                """, prior.Id, prior.CommandId, prior.Name, prior.Priority, prior.Notes, JsonSerializer.Serialize(prior.Lines, Wire.Json));
            await insert.ExecuteNonQueryAsync(token);
            await tx.CommitAsync(token);
        }
        Assert.Equal(receipt, await Save(prior));
        var snapshot = await projects.Snapshot(token);
        Assert.DoesNotContain(snapshot.Projects, p => p.Id == invalid.Id);
        Assert.Equal(new[] { high.Id, low.Id, prior.Id }, snapshot.Projects.Where(p => p.Lines[0].Catalog.Id == item.EntityId)
            .Select(p => p.Id));
        var retire = prior with { ExpectedRevision = 1, CommandId = Guid.NewGuid(), Archived = true };
        Assert.Equal("invalid_reference", (await Assert.ThrowsAsync<Fault>(() =>
            Save(retire with { Lines = [line with { Quantity = 3 }] }))).Code);
        Assert.Equal(2, (await Save(retire)).Revision);
        var reopen = prior with { ExpectedRevision = 2, CommandId = Guid.NewGuid() };
        Assert.Equal("invalid_reference", (await Assert.ThrowsAsync<Fault>(() => Save(reopen))).Code);
        Assert.Equal(3, (await Save(reopen with { Priority = 5 })).Revision);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task ConcurrentEditsKeepOrderedImmutableRevisionsAndReplayTheExactOriginalReceipt()
    {
        var token = TestContext.Current.CancellationToken;
        await using var db = IsolatedDatabase();
        var references = new References(db);
        var projects = new BuildProjects(db);
        var first = await references.Save(Catalog("Fictional windows"), Guid.NewGuid(), token);
        var second = await references.Save(Catalog("Fictional arches"), Guid.NewGuid(), token);
        var initial = Project(new(second.EntityId, second.Revision, 2), new(first.EntityId, first.Revision, 6));
        Task<Receipt> Save(BuildProjectCommand command) => projects.Save(command, Guid.NewGuid(), token);
        var original = await Save(initial);
        Assert.Equal((initial.CommandId, initial.Id, 1, "build-project"),
            (original.CommandId, original.EntityId, original.Revision, original.Kind));

        var workspace = await projects.Snapshot(token);
        Assert.Equal("build-projects", workspace.Scope);
        Assert.True(workspace.Complete);
        var created = Assert.Single(workspace.Projects, project => project.Id == initial.Id);
        Assert.Equal(new[] { second.EntityId, first.EntityId }, created.Lines.Select(line => line.Catalog.Id));
        Assert.Equal(new[] { 2, 6 }, created.Lines.Select(line => line.MissingQuantity));

        var editor = initial with { ExpectedRevision = original.Revision, Priority = 1, Archived = true };
        async Task<(BuildProjectCommand Command, Receipt? Receipt)> TrySave(string name)
        {
            var command = editor with { CommandId = Guid.NewGuid(), Name = name };
            try { return (command, await Save(command)); }
            catch (Fault fault) when (fault.Status == 409 && fault.Code == "revision_conflict") { return (command, null); }
        }

        var race = await Task.WhenAll(TrySave("First fictional editor"), TrySave("Second fictional editor"));
        var winner = Assert.Single(race, row => row.Receipt is not null);
        Assert.Single(race, row => row.Receipt is null);
        Assert.Equal(original, await Save(initial));
        Assert.Equal(winner.Receipt, await Save(winner.Command));
        Assert.Equal("command_mismatch", (await Assert.ThrowsAsync<Fault>(() => Save(initial with { Priority = 100 }))).Code);
        var latest = Assert.Single((await projects.Snapshot(token)).Projects, project => project.Id == initial.Id);
        Assert.Equal((winner.Command.CommandId, 2, winner.Command.Name, 1, true),
            (latest.CommandId, latest.Revision, latest.Name, latest.Priority, latest.Archived));

        await using var connection = await db.OpenConnectionAsync(token);
        var history = await Database.Rows(connection, null, """
            SELECT revision,command_id,name FROM brickvault.build_project_revisions WHERE project_id=$1 ORDER BY revision
            """, r => (r.GetInt32(0), r.GetGuid(1), r.GetString(2)), token, initial.Id);
        Assert.Equal(new[] { (1, initial.CommandId, initial.Name), (2, winner.Command.CommandId, winner.Command.Name) }, history);
        await using var access = Database.Query(connection, null, """
            SELECT has_table_privilege('brickvault.build_project_revisions','UPDATE')
                OR has_table_privilege('brickvault.build_project_revisions','DELETE')
                OR has_table_privilege('brickvault.build_project_revisions','TRUNCATE')
            """);
        Assert.Equal(false, await access.ExecuteScalarAsync(token));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task OnlyExactCurrentIntakeLinksToPutawayAndNoIntakeCountsAsCoverage()
    {
        var token = TestContext.Current.CancellationToken;
        await using var db = IsolatedDatabase();
        var references = new References(db);
        var receiving = new Receiving(db);
        var projects = new BuildProjects(db);
        var identity = Catalog("Fictional incoming plate");
        var item = await references.Save(identity, Guid.NewGuid(), token);
        var second = await references.Save(identity with { CommandId = Guid.NewGuid(), ColorId = 5 }, Guid.NewGuid(), token);
        var plan = Project(new BuildProjectLineInput(item.EntityId, item.Revision, 2));
        await projects.Save(plan, Guid.NewGuid(), token);
        async Task<BuildProjectLine> Read(bool intake = true) =>
            Assert.Single(Assert.Single((await projects.Snapshot(token, intake)).Projects, row => row.Id == plan.Id).Lines);
        var number = Guid.NewGuid().ToString("N");
        var purchase = await receiving.Save(new PurchaseCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = 0, Reference = number, Source = "Fictional build stock",
            Currency = "USD", OrderedQuantity = 6, PendingChargeMinor = null
        }, Guid.NewGuid(), token);
        Task<Receipt> Receive(Guid? id, int revision, string label) => receiving.Save(new DeliveryCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = revision, PurchaseId = purchase.EntityId,
            Reference = label, CatalogId = id, Quantity = 2, ItemCostMinor = null
        }, Guid.NewGuid(), token);
        var other = await Receive(second.EntityId, purchase.Revision, "Another color");
        var mixed = await Receive(null, other.Revision, "Unknown pieces");
        Assert.Empty((await Read()).AwaitingPutaway!);
        var delivery = await Receive(item.EntityId, mixed.Revision, "Incoming plates");
        var line = await Read();
        Assert.Equal((0L, 2), (line.AvailableQuantity, line.MissingQuantity));
        Assert.Equal(new ProjectPutawayReceipt(purchase.EntityId, number, delivery.EntityId, "Incoming plates", 2),
            Assert.Single(line.AwaitingPutaway!));
        var previous = await Read(false);
        Assert.DoesNotContain("awaitingPutaway", JsonSerializer.Serialize(previous, Wire.Json));
        await references.Save(identity with { CommandId = Guid.NewGuid(), Id = item.EntityId, ExpectedRevision = 1,
            Name = "Revised fictional plate" }, Guid.NewGuid(), token);
        Assert.Empty((await Read()).AwaitingPutaway!);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task AvailabilityMatchesReceiptStockAcrossBinsWithoutAllocatingProjectDemand()
    {
        var token = TestContext.Current.CancellationToken;
        await using var db = IsolatedDatabase();
        var references = new References(db);
        var receiving = new Receiving(db);
        var projects = new BuildProjects(db);
        var original = Catalog("Fictional build plate");
        var catalog = await references.Save(original, Guid.NewGuid(), token);
        var suffix = Guid.NewGuid().ToString("N")[..10].ToUpperInvariant();
        var codeA = "PROJECT-A-" + suffix;
        var codeB = "PROJECT-B-" + suffix;
        Task<Receipt> Bin(string code) => references.Save(new LocationCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = 0, Code = code, Name = "Fictional project bin"
        }, Guid.NewGuid(), token);
        var a = await Bin(codeA);
        var b = await Bin(codeB);
        var purchase = await receiving.Save(new PurchaseCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = 0, Reference = suffix, Source = "Fictional build inventory",
            Currency = "USD", OrderedQuantity = 8, PendingChargeMinor = null
        }, Guid.NewGuid(), token);
        var delivery = await receiving.Save(new DeliveryCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = purchase.Revision, PurchaseId = purchase.EntityId,
            Reference = "Fictional plates", CatalogId = catalog.EntityId, Quantity = 8, ItemCostMinor = 40
        }, Guid.NewGuid(), token);
        Task<Receipt> Place(Receipt bin, string code, int revision, int quantity) => receiving.Save(new PutawayCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = revision, PurchaseId = purchase.EntityId,
            DeliveryId = delivery.EntityId, CatalogId = catalog.EntityId, LocationId = bin.EntityId,
            ConfirmedLocationCode = code, Quantity = quantity
        }, Guid.NewGuid(), token);
        var first = await Place(a, codeA, delivery.Revision, 5);
        var second = await Place(b, codeB, first.Revision, 3);
        var backed = await receiving.Save(new OfferCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = second.Revision, PurchaseId = purchase.EntityId,
            CatalogId = catalog.EntityId, UnitPriceMinor = 100, Backing = [new(first.EntityId, 2)]
        }, Guid.NewGuid(), token);

        var line = new BuildProjectLineInput(catalog.EntityId, catalog.Revision, 6);
        var one = Project(line);
        var two = Project(line with { Quantity = 2 });
        var originalSave = await projects.Save(one, Guid.NewGuid(), token);
        await projects.Save(two, Guid.NewGuid(), token);
        BuildProjectLine From(BuildProjectWorkspace workspace, Guid id) =>
            Assert.Single(Assert.Single(workspace.Projects, row => row.Id == id).Lines);
        async Task<BuildProjectLine> Read() => From(await projects.Snapshot(token), one.Id);
        var full = await projects.Snapshot(token);
        Assert.Equal(6L, From(full, one.Id).AvailableQuantity);
        Assert.Equal(6L, From(full, two.Id).AvailableQuantity);

        var held = await new BuildHolds(db).Save(new StockHoldCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = purchase.EntityId, ExpectedRevision = backed.Revision,
            PositionId = first.EntityId, LocationId = a.EntityId, ConfirmedLocationCode = codeA,
            Quantity = 1, Purpose = "Existing model", Reason = "Fictional build hold"
        }, Guid.NewGuid(), token);
        var quarantined = await new StockQuarantines(db).Save(new StockQuarantineCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = purchase.EntityId, ExpectedRevision = held.Revision,
            PositionId = first.EntityId, LocationId = a.EntityId, ConfirmedLocationCode = codeA,
            CatalogId = catalog.EntityId, CatalogRevision = catalog.Revision, Quantity = 1, Reason = "Fictional damaged plate"
        }, Guid.NewGuid(), token);
        var remaining = await Read();
        Assert.Equal((4L, 2, 6), (remaining.AvailableQuantity, remaining.MissingQuantity, remaining.Quantity));
        Assert.Equal(new[] { new BuildProjectBin(a.EntityId, codeA, 1), new BuildProjectBin(b.EntityId, codeB, 3) }, remaining.Bins);

        await new StockCounts(db).Save(new StockCountCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = purchase.EntityId, ExpectedRevision = quarantined.Revision,
            PositionId = second.EntityId, LocationId = b.EntityId, ConfirmedLocationCode = codeB,
            CountedQuantity = 2, Reason = "Fictional shortage in the second bin"
        }, Guid.NewGuid(), token);
        var afterCount = await Read();
        Assert.Equal((1L, 5), (afterCount.AvailableQuantity, afterCount.MissingQuantity));
        Assert.Equal(a.EntityId, Assert.Single(afterCount.Bins).LocationId);

        var corrected = await references.Save(original with
        {
            CommandId = Guid.NewGuid(), Id = catalog.EntityId, ExpectedRevision = catalog.Revision, Name = "Revised fictional plate"
        }, Guid.NewGuid(), token);
        var staleLine = await Read();
        Assert.Equal((catalog.Revision, original.Name, corrected.Revision, 0L, 6),
            (staleLine.Catalog.Revision, staleLine.Catalog.Name, staleLine.CurrentRevision, staleLine.AvailableQuantity, staleLine.MissingQuantity));
        Assert.Empty(staleLine.Bins);
        var staleCommand = one with { CommandId = Guid.NewGuid(), ExpectedRevision = originalSave.Revision };
        var conflict = await Assert.ThrowsAsync<Fault>(() => projects.Save(staleCommand, Guid.NewGuid(), token));
        Assert.Equal((409, "revision_conflict"), (conflict.Status, conflict.Code));
        Assert.Equal(originalSave, await projects.Save(one, Guid.NewGuid(), token));

        var archive = staleCommand with { Archived = true, CommandId = Guid.NewGuid() };
        var altered = archive with { Lines = [archive.Lines[0] with { Quantity = 17 }] };
        Assert.Equal("revision_conflict", (await Assert.ThrowsAsync<Fault>(() =>
            projects.Save(altered, Guid.NewGuid(), token))).Code);
        var archived = await projects.Save(archive, Guid.NewGuid(), token);
        Assert.Equal(archived, await projects.Save(archive, Guid.NewGuid(), token));
        var retired = Assert.Single((await projects.Snapshot(token)).Projects, p => p.Id == archive.Id);
        Assert.True(retired.Archived);
        Assert.Equal(staleLine.Catalog, Assert.Single(retired.Lines).Catalog);
        var reopen = staleCommand with { ExpectedRevision = archived.Revision, CommandId = Guid.NewGuid() };
        Assert.Equal("revision_conflict", (await Assert.ThrowsAsync<Fault>(() =>
            projects.Save(reopen, Guid.NewGuid(), token))).Code);
    }

    private static BuildProjectCommand Project(params BuildProjectLineInput[] lines) => new()
    {
        CommandId = Guid.NewGuid(), Id = Guid.NewGuid(), ExpectedRevision = 0, Name = "Fictional build", Priority = 10,
        Notes = "Workshop exercise", Archived = false, Lines = lines
    };

    private static CatalogCommand Catalog(string name) => new()
    {
        CommandId = Guid.NewGuid(), ExpectedRevision = 0, ItemType = "part", ItemNumber = Guid.NewGuid().ToString("N"),
        Variant = null, Name = name, ColorId = 0, ColorState = "known", Condition = "new", Completeness = "complete",
        Source = "Fictional project catalog", License = "operator-owned", Mapping = "confirmed"
    };

    private static NpgsqlDataSource IsolatedDatabase()
    {
        var connection = Environment.GetEnvironmentVariable("BV_TEST_PROJECTS_DB");
        Assert.SkipWhen(string.IsNullOrEmpty(connection), "BV_TEST_PROJECTS_DB with a dedicated bv_m2_test_ database is required.");
        var settings = new NpgsqlConnectionStringBuilder(connection);
        Assert.True(settings.Host is "127.0.0.1" or "::1" && settings.Username == "bv_api" &&
            settings.Database == "bv_m2_test_projects");
        return NpgsqlDataSource.Create(settings.ConnectionString);
    }
}
