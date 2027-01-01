using System.Data;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class Receiving(NpgsqlDataSource db)
{
    public Task<Receipt> Save(ReceivingCommand request, Guid correlationId, CancellationToken token) =>
        Save(request, correlationId, token, priceScaleSupported: false);

    public async Task<Receipt> Save(ReceivingCommand request, Guid correlationId, CancellationToken token, bool priceScaleSupported,
        IntakeStations? intakeStations = null, Guid workspaceId = default)
    {
        request.Validate();
        var digest = request.Digest();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        if (await CommandJournal.Replay(connection, tx, request.CommandId, digest, token) is { } replay)
            return replay;
        var receipt = await SaveWithin(connection, tx, request, digest, correlationId, priceScaleSupported,
            intakeStations, workspaceId, token);
        await CommitReceiving(tx, token);
        return receipt;
    }

    private static async Task<Receipt> SaveWithin(NpgsqlConnection connection, NpgsqlTransaction tx,
        ReceivingCommand request, byte[] digest, Guid correlationId, bool priceScaleSupported,
        IntakeStations? intakeStations, Guid workspaceId, CancellationToken token, bool extendedFromUnitCost = false)
    {
        // A transport capability alone cannot attest to the provenance of a saved pre-upgrade command.
        var amountScaleVerified = request switch
        {
            PurchaseCommand p => p.AmountScaleVersion == 1,
            DeliveryCommand d => d.AmountScaleVersion is 1 or 2,
            InvoiceComponentCommand i => i.AmountScaleVersion == 1,
            _ => false
        };
        if (amountScaleVerified && !priceScaleSupported) throw ReceiptPrecision.Upgrade();

        var extraDigits = 0;
        if (request is DeliveryCommand { AmountScaleVersion: 2, ItemCostMinor: { } total } exact)
        {
            await using var read = Query(connection, tx,
                "SELECT currency FROM brickvault.purchases WHERE id=$1", exact.PurchaseId);
            var currency = await read.ExecuteScalarAsync(token) as string ??
                throw Rejected("revision_conflict", "This purchase has changed. Reload its current revision.");
            // A supplier can document one total that does not divide evenly.
            // Add Part and figure intake instead attest a precise per-piece amount.
            extraDigits = extendedFromUnitCost
                ? ReceiptPrecision.ItemCostDigits(currency, exact.Quantity, total)
                : ReceiptPrecision.DeliveryCostDigits(currency, total);
        }

        if (request is OfferCommand pricing)
        {
            var currency = pricing.Currency;
            if (currency is null)
            {
                // Existing purchase currency is immutable; no write has occurred on a rejected offer.
                await using var basis = Query(connection, tx, "SELECT currency FROM brickvault.purchases WHERE id=$1", pricing.PurchaseId);
                currency = await basis.ExecuteScalarAsync(token) as string ??
                    throw Rejected("revision_conflict", "This purchase has changed. Reload its current revision.");
            }
            OfferPriceScale.CheckNewOffer(currency, pricing.Currency is not null, priceScaleSupported);
        }

        var id = Guid.NewGuid();
        var revision = 1;
        if (request is PooledOfferCommand pool)
        {
            revision = await PooledOffers.AdvanceSources(connection, tx, pool, token);
        }
        else if (request is InvoiceComponentCommand component)
        {
            // The insert advances the purchase after checking the revision and invoice currency together.
            revision = component.ExpectedRevision + 1;
        }
        else if (request is PurchaseChange change)
        {
            await using var advance = Query(connection, tx, """
                UPDATE brickvault.purchases SET revision=revision+1
                WHERE id=$1 AND revision=$2 RETURNING revision
                """, change.PurchaseId, change.ExpectedRevision);
            revision = (await advance.ExecuteScalarAsync(token)) is int version ? version :
                throw Rejected("revision_conflict", "This purchase has changed. Reload its current revision.");
        }

        try
        {
            if (request is OfferCommand offer)
            {
                await SaveOffer(connection, tx, id, offer, token);
            }
            else
            {
                await using var insert = request switch
                {
                    PurchaseCommand p => Query(connection, tx, """
                        INSERT INTO brickvault.purchases(id,command_id,revision,reference,source,currency,
                            ordered_quantity,pending_charge_minor,pending_charge_scale_verified)
                        VALUES ($1,$2,1,$3,$4,$5,$6,$7,$8)
                        """, id, p.CommandId, p.Reference, p.Source, p.Currency, p.OrderedQuantity,
                        Nullable(NpgsqlDbType.Integer, p.PendingChargeMinor), amountScaleVerified),
                    InvoiceComponentCommand i => Query(connection, tx, """
                        INSERT INTO brickvault.purchase_invoice_components
                            (id,command_id,purchase_id,expected_revision,component_kind,amount_minor,currency,source,amount_scale_verified,effective_date)
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                        """, id, i.CommandId, i.PurchaseId, i.ExpectedRevision, i.ComponentKind,
                        Nullable(NpgsqlDbType.Integer, i.AmountMinor), i.Currency, i.Source, amountScaleVerified, Nullable(NpgsqlDbType.Date,i.EffectiveDate)),
                    DeliveryCommand d => Query(connection, tx, """
                        INSERT INTO brickvault.deliveries(id,command_id,purchase_id,reference,quantity,
                            catalog_id,item_cost_minor,set_contents,item_cost_scale_verified,figure_grade,buyer_note,private_note,item_cost_extra_digits)
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,NULLIF($11,''),NULLIF($12,''),$13)
                        """, id, d.CommandId, d.PurchaseId, d.Reference, d.Quantity,
                        Nullable(NpgsqlDbType.Uuid, d.CatalogId), Nullable(NpgsqlDbType.Numeric, d.ItemCostMinor),
                        SetContents.Parameter(d.SetContents), amountScaleVerified, Nullable(NpgsqlDbType.Text, d.StockNotes?.Grade),
                        Nullable(NpgsqlDbType.Text, d.StockNotes?.BuyerNote), Nullable(NpgsqlDbType.Text, d.StockNotes?.PrivateNote), extraDigits),
                    PutawayCommand p => Query(connection, tx, """
                        INSERT INTO brickvault.placements(id,command_id,purchase_id,delivery_id,catalog_id,
                            location_id,location_code,quantity,confirmed_catalog_revision,set_contents)
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                        """, id, p.CommandId, p.PurchaseId, p.DeliveryId, p.CatalogId, p.LocationId,
                        p.ConfirmedLocationCode, p.Quantity, Nullable(NpgsqlDbType.Integer, p.ConfirmedCatalogRevision), SetContents.Parameter(p.SetContents)),
                    _ => throw new InvalidOperationException()
                };
                await insert.ExecuteNonQueryAsync(token);
            }

            if (request is DeliveryCommand { IntakeConfirmation: { } proof } delivery)
            {
                if (intakeStations is null || workspaceId == Guid.Empty)
                    throw new Fault(409, "station_evidence_unavailable", "Reconnect to the workspace before using station evidence.");
                await IntakeReceiptEvidence.Attach(connection, tx, intakeStations, workspaceId, id, delivery, proof, token);
            }
            if (request is DeliveryCommand { IntakeLabel: { } label })
                await IntakeReceiptEvidence.SaveIntent(connection, tx, id, workspaceId, label, token);
            var receipt = new Receipt(request.CommandId, id, revision, request.Kind, correlationId);
            await CommandJournal.Append(connection, tx, receipt, digest, "record-receiving", token);
            return receipt;
        }
        catch (PostgresException ex) when (IsReceivingRejection(ex)) { throw ReceivingRejection(ex); }
    }

    private static async Task CommitReceiving(NpgsqlTransaction tx, CancellationToken token)
    {
        // The original receiving contract also classifies failures from deferred storage guards.
        try { await tx.CommitAsync(token); }
        catch (PostgresException ex) when (IsReceivingRejection(ex)) { throw ReceivingRejection(ex); }
    }

    private static bool IsReceivingRejection(PostgresException error) =>
        error.SqlState == PostgresErrorCodes.UniqueViolation || error.ConstraintName is
            "stock_grade_mismatch" or "stock_notes_shape" or "stock_description_mismatch" or
            "invoice_revision_conflict" or "invoice_currency_mismatch" or "finished_draft_conflict" or
            "receiving_quantity" or "receiving_catalog" or "receiving_catalog_reconfirmation" or
            "receiving_delivery" or "receiving_bin" or "receiving_backing" or "project_checkout_backing" or "stock_shortage_open" or "reserved_stock_unavailable" or
            "quarantine_capacity_unavailable" or "location_destination_archived" or "location_capacity_exceeded" or
            "set_contents_unverified" or "set_contents_mismatch" or "set_contents_not_set";

    private static Fault ReceivingRejection(PostgresException error) => error.SqlState == PostgresErrorCodes.UniqueViolation
        ? Rejected("duplicate_receiving_reference", "This purchase or delivery reference already exists.")
        : error.ConstraintName switch
        {
            "stock_grade_mismatch" or "stock_notes_shape" => Rejected("stock_notes_invalid", "Check the item's condition, grade and notes before saving."),
            "stock_description_mismatch" => Rejected("stock_description_mismatch", "Choose stock with the same buyer-visible description for this offer."),
            "finished_draft_conflict" => Rejected("revision_conflict", "The offer identifier is already in use. Reload and review the draft."),
            "invoice_revision_conflict" => Rejected("revision_conflict", "This purchase has changed. Reload its current revision."),
            "invoice_currency_mismatch" => Rejected("invoice_currency_mismatch", "Record the component in the purchase currency."),
            "location_destination_archived" => LocationRegistry.ArchivedDestination(),
            "location_capacity_exceeded" => LocationCapacities.Rejection(error),
            "stock_shortage_open" => Fault.StockShortageOpen(),
            "set_contents_unverified" or "set_contents_mismatch" or "set_contents_not_set" => SetContents.Conflict(error.ConstraintName),
            "quarantine_capacity_unavailable" => StockQuarantines.ProtectedCapacity(),
            "project_checkout_backing" => Rejected("reserved_stock_unavailable",
                "This position still has checked-out pieces. Transfer free pieces to a different bin before using them for an offer."),
            "reserved_stock_unavailable" => Rejected("reserved_stock_unavailable", "Choose units that are free of build holds and other backing."),
            "receiving_quantity" => Rejected("quantity_unavailable", "There are fewer units available for this action."),
            "receiving_catalog" => Rejected("catalog_ineligible", "Confirm a matching, eligible catalog identity and condition."),
            "receiving_catalog_reconfirmation" => Rejected("catalog_reconfirmation_required",
                "Review the current catalog identity and confirm its revision before putting away unidentified or changed stock."),
            "receiving_delivery" => Rejected("delivery_mismatch", "Select a delivery from this purchase."),
            "receiving_bin" => Rejected("bin_confirmation_mismatch", "The confirmed code must match the selected bin."),
            _ => Rejected("backing_mismatch", "Select matching stock placements that are available to back this offer.")
        };

    private static Fault Rejected(string code, string message) => new(409, code, message);

    private static async Task SaveOffer(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id,
        OfferCommand offer, CancellationToken token)
    {
        await using var create = Query(connection, tx, """
            INSERT INTO brickvault.offers(id,command_id,purchase_id,catalog_id,catalog_revision,unit_price_minor,currency,price_scale_verified,set_contents,buyer_description)
            SELECT $1,$2,p.id,c.id,c.revision,$5,COALESCE($6,p.currency),true,$8,brickvault.position_buyer_description($9)
            FROM brickvault.catalog c JOIN brickvault.purchases p ON p.id=$3
            WHERE c.id=$4 AND c.integration_eligible AND ($7::integer IS NULL OR c.revision=$7) FOR SHARE OF c
            RETURNING catalog_revision
            """, id, offer.CommandId, offer.PurchaseId, offer.CatalogId, offer.UnitPriceMinor, Nullable(NpgsqlDbType.Varchar, offer.Currency),
            Nullable(NpgsqlDbType.Integer, (offer as PooledOfferCommand)?.ExpectedCatalogRevision), SetContents.Parameter(offer.SetContents),
            offer.Backing[0].PlacementId);
        if (await create.ExecuteScalarAsync(token) is not int revision)
            throw Rejected("catalog_ineligible", "Confirm a matching, eligible catalog identity and condition.");
        IEnumerable<OfferSourceCommand> sources = offer is PooledOfferCommand pooled ? pooled.Sources :
            [new OfferSourceCommand(offer.PurchaseId, offer.ExpectedRevision, offer.Backing)];
        var allocations = sources.SelectMany(source => source.Backing.Select(line =>
            (source.PurchaseId, line.PlacementId, line.Quantity))).ToArray();
        await using var backing = Query(connection, tx, """
            INSERT INTO brickvault.offer_backing(purchase_id,offer_id,placement_id,catalog_id,catalog_revision,quantity)
            SELECT purchase_id,$1,placement_id,$2,$3,quantity
              FROM unnest($4::uuid[],$5::uuid[],$6::integer[]) AS placements(purchase_id,placement_id,quantity)
            ORDER BY purchase_id,placement_id
            """, id, offer.CatalogId, revision, allocations.Select(b => b.PurchaseId).ToArray(),
            allocations.Select(b => b.PlacementId).ToArray(), allocations.Select(b => b.Quantity).ToArray());
        await backing.ExecuteNonQueryAsync(token);
    }

    public async Task<ReceivingWorkspace> LegacySnapshot(CancellationToken token, bool priceScaleSupported = false)
    {
        var snapshot = await CurrentSnapshot(acceptHolds: false, token, priceScaleSupported);
        if (snapshot.Purchases.SelectMany(p => p.Offers).Any(offer => offer.Backing.Count > 64))
            throw new Fault(426, "receiving_client_upgrade_required",
                "This offer spans more stock positions than this client supports. Update Workbench to read the full receiving snapshot.");
        return snapshot;
    }

    public async Task<ReceivingWorkspace> CurrentSnapshot(bool acceptHolds, CancellationToken token, bool priceScaleSupported = false)
    {
        var snapshot = await LossSnapshot(token, recoveries: true, priceScaleSupported: priceScaleSupported);
        if (snapshot.Purchases.SelectMany(p => p.Deliveries).Any(d => d.Fulfillment is not null))
            throw new Fault(426,"fulfillment_client_upgrade_required","Update Workbench to see stock in tote, parcel and carrier custody.");
        if (!acceptHolds && snapshot.Purchases.Any(p => p.Balances.Reserved > 0))
            throw new Fault(426, "receiving_client_upgrade_required",
                "Active build holds require a newer Workbench. Update Workbench to read the reserved stock and receiving balances.");
        if (snapshot.Purchases.SelectMany(p => p.Deliveries).Any(d => d.LostQuantity > 0))
            throw new Fault(426, "receiving_client_upgrade_required",
                "Posted stock losses require a newer Workbench. Update Workbench to distinguish original receipt quantities, posted losses and current stock.");
        if (snapshot.Purchases.SelectMany(p => p.Offers).Any(o => o.Backing.Count == 0))
            throw new Fault(426, "receiving_client_upgrade_required",
                "An offer has no remaining backing. Update Workbench to see the offer and its current allocation.");
        if (snapshot.Purchases.SelectMany(p => p.Deliveries).Any(d => d.RecoveryTotals?.RecoveredQuantity > 0))
            throw StockLossRecoveries.Upgrade();
        return BeforeLossContract(snapshot);
    }

    public Task<ReceivingWorkspace> Snapshot(CancellationToken token) => CurrentSnapshot(true, token);

    private static ReceivingWorkspace BeforeLossContract(LossReceivingWorkspace snapshot) =>
        new(snapshot.Scope, snapshot.AsOf, snapshot.Complete, snapshot.Purchases.Select(p =>
            new PurchaseRow(p.Id, p.Revision, p.Reference, p.Source, p.Currency, p.OrderedQuantity, p.PendingChargeMinor,
                p.Deliveries.Select(d => new DeliveryRow(d.Id, d.Reference, d.Quantity, d.CatalogId, d.CatalogRevision,
                    d.ItemCostMinor, d.IntakeQuantity, d.Placements,d.SetContents,d.ItemCostPrecision,d.StockNotes)).ToList(), p.Offers,
                p.Balances, p.PendingChargePrecision)).ToList());

    public async Task<LossReceivingWorkspace> LossSnapshot(CancellationToken token, bool quarantine = false,
        bool recoveries = false, bool partOuts = false, bool pooledOffers = false, bool invoiceComponents = false,
        bool invoiceAllocations = true, bool priceScaleSupported = false)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(connection, tx, token);
        await using var clock = Query(connection, tx, "SELECT transaction_timestamp()");
        var asOf = (DateTime)(await clock.ExecuteScalarAsync(token))!;
        var invoices = await PurchaseInvoices.Read(connection, tx, invoiceComponents, invoiceAllocations, token);

        var purchases = await Rows(connection, tx, """
            SELECT id,revision,reference,source,currency,ordered_quantity,pending_charge_minor,
                brickvault.recorded_money_precision(currency,pending_charge_minor,pending_charge_scale_verified)
            FROM brickvault.purchases ORDER BY reference,id
            """, r => (Id: r.GetGuid(0), Revision: r.GetInt32(1), Reference: r.GetString(2),
            Source: r.GetString(3), Currency: r.GetString(4), Ordered: r.GetInt32(5),
            Charge: Optional<int>(r,6), ChargePrecision: r.GetString(7)), token);
        var placements = (await Rows(connection, tx, """
            SELECT delivery_id,p.id,p.catalog_id,p.catalog_revision,p.location_id,p.location_code,p.quantity,
                COALESCE((SELECT sum(b.quantity) FROM brickvault.current_offer_backing b WHERE b.placement_id=p.id),0)::integer,
                c.integration_eligible AND c.revision=p.catalog_revision AND (c.item_type<>'set' OR contents.set_contents IS NOT NULL)
                    AND NOT EXISTS (SELECT FROM brickvault.active_checkout_positions WHERE position_id=p.id)
                    AND NOT EXISTS (SELECT 1 FROM brickvault.stock_shortage_cases sc WHERE sc.position_id=p.id AND sc.resolved_by_command_id IS NULL),
                (COALESCE((SELECT sum(h.remaining_quantity) FROM brickvault.current_build_holds h WHERE h.position_id=p.id),0)
                    + COALESCE((SELECT b.quantity FROM brickvault.current_buyer_reservation_totals b WHERE b.position_id=p.id),0))::integer,
                COALESCE((SELECT q.quantity FROM brickvault.current_position_quarantine q WHERE q.position_id=p.id),0),contents.set_contents
            FROM brickvault.current_placement_stock p JOIN brickvault.catalog c ON c.id=p.catalog_id
            LEFT JOIN brickvault.position_set_contents contents ON contents.position_id=p.id
            WHERE p.quantity > 0
            ORDER BY p.location_code,p.id
            """, r =>
        {
            var quantity = r.GetInt32(6);
            var backed = r.GetInt32(7);
            var reserved = r.GetInt32(9);
            var unavailable = r.GetInt32(10);
            return (DeliveryId: r.GetGuid(0), Reserved: reserved, Quarantined: unavailable, Value: new PlacementRow(r.GetGuid(1),
                r.GetGuid(2), r.GetInt32(3), r.GetGuid(4), r.GetString(5), quantity, backed,
                r.GetBoolean(8) ? quantity - backed - reserved - unavailable : 0, SetContents.Read(r,11)));
        }, token)).ToLookup(r => r.DeliveryId);
        var deliveries = (await Rows(connection, tx, """
            SELECT d.purchase_id,d.id,d.reference,d.quantity,d.catalog_id,d.catalog_revision,d.item_cost_minor,
                losses.active_lost_quantity::integer,losses.active_allocated_item_cost_minor,
                d.item_cost_minor-losses.active_allocated_item_cost_minor-po.transformed_out_item_cost_minor-coalesce(f.cogs,0),
                losses.gross_lost_quantity::bigint,losses.recovered_quantity::bigint,
                trim_scale(losses.gross_allocated_item_cost_minor)::text,trim_scale(losses.restored_item_cost_minor)::text,
                po.parent_transformation_id,po.source_delivery_id,po.source_position_id,
                po.transformed_out_quantity,po.transformed_out_item_cost_minor,d.set_contents,
                f.outside_bin,f.buyer_custody,f.recovery,f.dispatched,f.cogs,precision.item_cost_precision,
                d.figure_grade,d.buyer_note,d.private_note,
                EXISTS (SELECT FROM brickvault.figure_bags b WHERE b.delivery_id=d.id AND NOT b.placed_directly) AND po.transformed_out_quantity=0
            FROM brickvault.deliveries d JOIN brickvault.delivery_loss_balances losses ON losses.delivery_id=d.id
            JOIN brickvault.delivery_part_out_balances po ON po.delivery_id=d.id LEFT JOIN brickvault.fulfillment_delivery_totals f ON f.delivery_id=d.id
            JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=d.id
            ORDER BY d.reference,d.id
            """, r =>
        {
            var quantity = r.GetInt32(3);
            var positions = placements[r.GetGuid(1)];
            var values = positions.Select(p => p.Value).ToList();
            var lost = r.GetInt32(7);
            var transformed = LayerPartOut.Read(r, 14, partOuts);
            var fulfillment = FulfilledLayer.Read(r,20);
            return (PurchaseId: r.GetGuid(0), Reserved: positions.Sum(p => p.Reserved) + (fulfillment?.BuyerCustodyQuantity ?? 0), Quarantined: positions.Sum(p => p.Quarantined) + (fulfillment?.RecoveryQuantity ?? 0),
                Value: new LossDeliveryRow(r.GetGuid(1), r.GetString(2), quantity, Optional<Guid>(r,4), Optional<int>(r,5),
                    Optional<decimal>(r,6), quantity - lost - (transformed?.ConsumedQuantity ?? 0) - values.Sum(p => p.Quantity) - (fulfillment?.OutsideBinQuantity ?? 0) - (fulfillment?.NetShippedQuantity ?? 0), values, lost,
                    Optional<decimal>(r,8), Optional<decimal>(r,9), RecoveryTotals: DeliveryRecoveryTotals.Read(r, 10, recoveries),
                    PartOut: transformed, SetContents: SetContents.Read(r,19), Fulfillment: fulfillment, ItemCostPrecision: r.GetString(25), StockNotes: StockNotes.Read(r), AwaitingParts: r.GetBoolean(29)));
        }, token)).ToLookup(r => r.PurchaseId);
        var offers = await ReadOffers(connection, tx, pooledOffers, token);
        return new LossReceivingWorkspace("receiving", asOf, true, purchases.Select(p =>
        {
            var layers = deliveries[p.Id];
            var all = layers.Select(d => quarantine ? d.Value with { QuarantinedQuantity = d.Quarantined } : d.Value).ToList();
            var supplier = all.Where(d => d.PartOut?.ParentTransformationId is null).ToList();
            var derived = partOuts ? all.Where(d => d.PartOut?.ParentTransformationId is not null).ToList() : null;
            var components = invoices?[p.Id].ToList();
            if (!priceScaleSupported && !OfferPriceScale.CanInterpret(p.Currency, false) &&
                (p.Charge is not null and not 0 || all.Any(d => d.ItemCostMinor is not null and not 0 ||
                    d.ItemCostPrecision == "precision-unknown") || components?.Any(c => c.AmountMinor is not null and not 0) == true))
                throw ReceiptPrecision.Upgrade();
            var balances = Balance(all, supplier, layers.Sum(d => (long)d.Reserved), layers.Sum(d => (long)d.Quarantined),
                layers.Where(d => ReceiptPrecision.Known(d.Value.ItemCostPrecision)).Sum(d => (long)d.Reserved + d.Quarantined),
                ReceiptPrecision.Known(p.ChargePrecision) ? p.Charge : null);
            var invoice = components is null ? null : PurchaseInvoice.From(components, supplier, balances.KnownItemCostMinor, priceScaleSupported);
            if (!priceScaleSupported)
            {
                supplier = supplier.Select(d => d with { ItemCostPrecision = null }).ToList();
                derived = derived?.Select(d => d with { ItemCostPrecision = null }).ToList();
            }
            return new LossPurchaseRow(p.Id, p.Revision, p.Reference, p.Source, p.Currency, p.Ordered, p.Charge,
                supplier, offers[p.Id].ToList(), balances, derived, invoice, priceScaleSupported ? p.ChargePrecision : null);
        }).ToList());
    }

    private static async Task<ILookup<Guid, OfferRow>> ReadOffers(NpgsqlConnection connection, NpgsqlTransaction tx,
        bool pooledOffers, CancellationToken token)
    {
        // Original allocations retain source membership after transfer, loss or withdrawal to zero.
        var sources = (await Rows(connection, tx, """
            SELECT DISTINCT offer_id,purchase_id FROM brickvault.offer_backing ORDER BY offer_id,purchase_id
            """, r => (Offer: r.GetGuid(0), Purchase: r.GetGuid(1)), token)).ToLookup(r => r.Offer, r => r.Purchase);
        var backing = (await Rows(connection, tx, """
            SELECT b.offer_id,p.purchase_id,b.placement_id,b.quantity FROM brickvault.current_offer_backing b
            JOIN brickvault.placement_positions p ON p.id=b.placement_id ORDER BY b.offer_id,p.purchase_id,b.placement_id
            """, r => (Offer: r.GetGuid(0), Purchase: r.GetGuid(1), Line: new BackingRow(r.GetGuid(2),r.GetInt32(3))),
            token)).ToLookup(r => (r.Offer,r.Purchase), r => r.Line);
        var offers = await Rows(connection, tx, """
            SELECT o.purchase_id,o.id,o.catalog_id,o.catalog_revision,o.currency,o.unit_price_minor,
                c.integration_eligible AND c.revision=o.catalog_revision,o.price_scale_verified,o.set_contents,o.buyer_description
            FROM brickvault.offers o JOIN brickvault.catalog c ON c.id=o.catalog_id ORDER BY o.id
            """, r =>
        {
            var id = r.GetGuid(1);
            var contributions = sources[id].Select(purchase =>
            {
                var lines = backing[(id,purchase)].ToList();
                return new OfferSource(purchase, lines, lines.Sum(a => a.Quantity));
            }).ToList();
            OfferPool? pool = null;
            if (contributions.Count > 1)
            {
                if (!pooledOffers) throw PooledOffers.Upgrade();
                pool = new OfferPool(r.GetGuid(0), contributions.Sum(source => source.BackedQuantity), contributions);
            }
            return contributions.Select(source => (source.PurchaseId, Value: new OfferRow(id,r.GetGuid(2),
                r.GetInt32(3),r.GetString(4),r.GetInt32(5),source.Backing,source.BackedQuantity,PublishedQuantity: 0,
                BackingCurrent: (pool?.TotalBackedQuantity ?? source.BackedQuantity) > 0 && r.GetBoolean(6),
                PriceScaleVerified: OfferPriceScale.Verified(r.GetString(4), r.GetBoolean(7)), Pool: pool, SetContents: SetContents.Read(r,8),
                BuyerDescription: r["buyer_description"] as string))).ToList();
        }, token);
        return offers.SelectMany(rows => rows).ToLookup(r => r.PurchaseId, r => r.Value);
    }

    private static StockBalances Balance(IReadOnlyList<LossDeliveryRow> deliveries, IReadOnlyList<LossDeliveryRow> supplier,
        long reserved, long quarantined, long knownBlocked, int? pendingChargeMinor)
    {
        var onHand = deliveries.Sum(d => (long)d.Quantity - d.LostQuantity - (d.PartOut?.ConsumedQuantity ?? 0) - (d.Fulfillment?.NetShippedQuantity ?? 0));
        var unavailable = deliveries.Sum(d => (long)d.IntakeQuantity) + quarantined;
        var free = onHand - unavailable - reserved;
        var backed = deliveries.SelectMany(d => d.Placements).Sum(p => (long)p.BackedQuantity);
        var knownFree = deliveries.Where(d => ReceiptPrecision.Known(d.ItemCostPrecision))
            .Sum(d => (long)d.Quantity - d.LostQuantity - (d.PartOut?.ConsumedQuantity ?? 0) - (d.Fulfillment?.NetShippedQuantity ?? 0) - d.IntakeQuantity) - knownBlocked;
        var documentedPurchaseCosts = supplier.Where(d => ReceiptPrecision.Known(d.ItemCostPrecision)).ToList();
        decimal? known = documentedPurchaseCosts.Count == 0 ? null : documentedPurchaseCosts.Sum(d => d.ItemCostMinor!.Value);
        decimal? components = known.HasValue || pendingChargeMinor.HasValue
            ? known.GetValueOrDefault() + pendingChargeMinor.GetValueOrDefault() : null;
        return new StockBalances(onHand, unavailable, reserved, free, backed, free - backed,
            PublishedQuantity: 0, knownFree, free - knownFree, known, components);
    }
}
