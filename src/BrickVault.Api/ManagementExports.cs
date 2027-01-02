using System.Data;
using System.Globalization;
using System.Text;
using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed class ManagementExports(NpgsqlDataSource db)
{
    private sealed record StockExport(string Sql, string[] Columns, string[] Additive);
    private static readonly StockExport Offers = new("""
        SELECT o.currency,o.id,b.inventory_id::text,b.id,o.purchase_id,o.catalog_id,o.catalog_revision,
            c.id IS NOT NULL,c.item_type,c.item_number,c.variant,c.color_id,c.color_state,c.condition,c.completeness,
            (o.set_contents & 1) <> 0,(o.set_contents & 2) <> 0,o.unit_price_minor,o.price_scale_verified,
            counts.units,counts.sources,counts.purchases,
            CASE WHEN price.price_precision<>'precision-unknown' THEN counts.units::numeric * o.unit_price_minor END,
            price.price_precision, CASE WHEN price.price_precision='precision-unknown' THEN counts.units ELSE 0 END,
            confirmed.unit_price_minor, confirmed.currency,
            confirmed.confirmed_at, confirmed.intent_id, confirmed.attempt_id
        FROM brickvault.offers o LEFT JOIN brickvault.catalog c ON c.id=o.catalog_id
            AND c.revision=o.catalog_revision AND c.license IN ('operator-owned','permitted')
        LEFT JOIN brickvault.current_sim_lot_bindings b ON b.offer_id=o.id
        LEFT JOIN brickvault.pricing_confirmed_prices confirmed ON confirmed.binding_id=b.id
        CROSS JOIN LATERAL (SELECT brickvault.recorded_money_precision(o.currency,o.unit_price_minor,o.price_scale_verified) AS price_precision) price
        CROSS JOIN LATERAL (
          SELECT coalesce(sum(a.quantity),0)::bigint units,count(*) sources,count(DISTINCT p.purchase_id) purchases
          FROM brickvault.current_offer_backing a JOIN brickvault.placement_positions p ON p.id=a.placement_id
          WHERE a.offer_id=o.id AND a.quantity>0
        ) counts
        UNION ALL
        -- Keep closed offers at zero like receipt-backed drafts. A project
        -- unit has no single origin purchase, even when it used one donor.
        SELECT e.currency,e.offer_id,b.inventory_id::text,b.command_id,NULL,e.catalog_id,e.catalog_revision,
            c.id IS NOT NULL,c.item_type,c.item_number,c.variant,c.color_id,c.color_state,c.condition,c.completeness,
            (e.set_contents & 1) <> 0,(e.set_contents & 2) <> 0,e.unit_price_minor,true,
            stock.units,stock.units,0,stock.units::numeric * e.unit_price_minor,
            brickvault.recorded_money_precision(e.currency,e.unit_price_minor,true),0,
            NULL,NULL,NULL,NULL,NULL
        FROM brickvault.finished_draft_events e
        LEFT JOIN brickvault.current_finished_ownership b ON b.offer_id=e.offer_id AND b.action='bind'
        LEFT JOIN brickvault.catalog c ON c.id=e.catalog_id AND c.revision=e.catalog_revision AND c.license IN ('operator-owned','permitted')
        LEFT JOIN brickvault.current_finished_drafts d ON d.position_id=e.position_id
        CROSS JOIN LATERAL (SELECT CASE WHEN d.active AND d.offer_id=e.offer_id
            AND NOT EXISTS (SELECT FROM brickvault.current_finished_buyers buyer WHERE buyer.position_id=e.position_id)
            THEN 1 ELSE 0 END AS units) stock
        WHERE e.action='create'
        ORDER BY 1,2
        """,
        ["offer_id","simulator_lot_id","binding_id","origin_purchase_id","catalog_id","catalog_revision",
         "catalog_details_available","item_type","item_number","variant","color_id","color_state","condition","completeness","includes_box","includes_instructions",
         "draft_unit_price_minor","price_scale_recorded","backed_units","source_positions","source_purchases","known_draft_value_minor",
         "draft_price_precision","unverified_draft_units",
         "confirmed_unit_price_minor","confirmed_currency","confirmed_at_utc","confirmation_intent_id","confirmation_attempt_id"],
        ["backed_units","known_draft_value_minor","unverified_draft_units"]);

    private static readonly StockExport Backing = new("""
        SELECT o.currency,o.id,b.inventory_id::text,p.purchase_id,p.delivery_id,p.id,p.location_id,l.code,
            p.catalog_id,p.catalog_revision,c.id IS NOT NULL,c.item_number,c.variant,source.quantity
        FROM brickvault.current_offer_backing source JOIN brickvault.offers o ON o.id=source.offer_id
        JOIN brickvault.current_placement_stock p ON p.id=source.placement_id
        JOIN brickvault.locations l ON l.id=p.location_id
        LEFT JOIN brickvault.catalog c ON c.id=p.catalog_id AND c.revision=p.catalog_revision AND c.license IN ('operator-owned','permitted')
        LEFT JOIN brickvault.current_sim_lot_bindings b ON b.offer_id=o.id
        WHERE source.quantity>0
        UNION ALL
        SELECT d.currency,d.offer_id,b.inventory_id::text,NULL,NULL,d.position_id,p.location_id,l.code,
            d.catalog_id,d.catalog_revision,c.id IS NOT NULL,c.item_number,c.variant,1
        FROM brickvault.current_finished_drafts d
        LEFT JOIN brickvault.current_finished_ownership b ON b.offer_id=d.offer_id AND b.action='bind'
        JOIN brickvault.current_project_outputs p ON p.command_id=d.position_id
        JOIN brickvault.locations l ON l.id=p.location_id
        LEFT JOIN brickvault.catalog c ON c.id=d.catalog_id AND c.revision=d.catalog_revision AND c.license IN ('operator-owned','permitted')
        WHERE d.active AND NOT EXISTS (SELECT FROM brickvault.current_finished_buyers buyer WHERE buyer.position_id=d.position_id)
        ORDER BY 1,2,6
        """,
        ["offer_id","simulator_lot_id","purchase_id","delivery_id","position_id","location_id","location_code",
         "catalog_id","catalog_revision","catalog_details_available","item_number","variant","backed_units"], ["backed_units"]);

    private static readonly StockExport Receipts = new("""
        SELECT buy.currency,buy.id,buy.reference,d.id,d.reference,po.source_delivery_id,po.parent_transformation_id,
            d.catalog_id,d.catalog_revision,c.id IS NOT NULL,c.item_number,c.variant,a.occurred_at,
            d.quantity,coalesce(placed.units,0),d.quantity-coalesce(placed.units,0)
                -(EXISTS (SELECT FROM brickvault.figure_repairs r WHERE r.bag_delivery_id=d.id))::integer,coalesce(bins.units,0),
            coalesce(f.buyer_custody,0),coalesce(f.recovery,0),coalesce(f.dispatched,0),loss.active_lost_quantity,
            po.transformed_out_quantity,
            d.quantity-loss.active_lost_quantity-po.transformed_out_quantity-coalesce(f.dispatched,0),
            basis.original_item_cost_minor,
            basis.remaining_item_cost_minor,basis.remaining_landed_adjustment_minor,basis.known_lost_adjustment_minor,
            basis.unallocated_transform_adjustment_minor,basis.landed_coverage_complete,
            basis.raw_item_cost_minor,basis.item_cost_precision,basis.root_delivery_id,basis.known_basis_units
        FROM brickvault.deliveries d JOIN brickvault.purchases buy ON buy.id=d.purchase_id
        LEFT JOIN brickvault.catalog c ON c.id=d.catalog_id AND c.revision=d.catalog_revision AND c.license IN ('operator-owned','permitted')
        LEFT JOIN brickvault.audit a ON a.command_id=d.command_id
        JOIN brickvault.financial_receipt_basis basis ON basis.delivery_id=d.id
        JOIN brickvault.delivery_loss_balances loss ON loss.delivery_id=d.id
        JOIN brickvault.delivery_part_out_balances po ON po.delivery_id=d.id
        LEFT JOIN brickvault.fulfillment_delivery_totals f ON f.delivery_id=d.id
        CROSS JOIN LATERAL (SELECT sum(quantity)::bigint units FROM brickvault.placements WHERE delivery_id=d.id) placed
        CROSS JOIN LATERAL (SELECT sum(quantity)::bigint units FROM brickvault.current_placement_stock WHERE delivery_id=d.id) bins
        ORDER BY buy.currency,buy.id,d.id
        """,
        ["purchase_id","purchase_reference","delivery_id","delivery_reference","source_delivery_id","transformation_id","catalog_id",
         "catalog_revision","catalog_details_available","item_number","variant","received_at_utc","received_layer_units","original_putaway_units","unplaced_units","bin_units",
         "buyer_custody_units","recovery_custody_units","net_shipped_units","net_lost_units","transformed_out_units","on_hand_units",
         "original_item_basis_minor","remaining_item_basis_minor","remaining_landed_adjustment_minor","lost_landed_adjustment_minor",
         "unallocated_transform_adjustment_minor","landed_coverage_complete","recorded_item_cost_minor","item_cost_precision",
         "basis_root_delivery_id","known_basis_units"],
        ["unplaced_units","bin_units","buyer_custody_units","recovery_custody_units","net_shipped_units","net_lost_units",
         "on_hand_units","remaining_item_basis_minor","remaining_landed_adjustment_minor","lost_landed_adjustment_minor",
         "unallocated_transform_adjustment_minor","known_basis_units"]);

    private static readonly StockExport Positions = new("""
        SELECT buy.currency,p.purchase_id,buy.reference,p.delivery_id,d.reference,p.id,p.origin_placement_id,p.location_id,l.code,
            p.catalog_id,p.catalog_revision,c.id IS NOT NULL,c.item_type,c.item_number,c.variant,c.color_id,c.color_state,c.condition,c.completeness,
            (setinfo.set_contents & 1) <> 0,(setinfo.set_contents & 2) <> 0,p.quantity,
            coalesce((SELECT sum(b.quantity) FROM brickvault.current_offer_backing b WHERE b.placement_id=p.id),0)::bigint,
            coalesce((SELECT sum(h.remaining_quantity) FROM brickvault.current_build_holds h WHERE h.position_id=p.id),0)::bigint,
            coalesce(res.quantity,0),coalesce(q.quantity,0),
            basis.basis_minor,basis.landed_adjustment_minor,basis.landed_coverage_complete,basis.item_cost_precision,basis.known_basis_units,
            'receipt'::text,NULL::uuid,NULL::text,NULL::int,NULL::int,NULL::int,NULL::text,NULL::bool,NULL::bool,
            NULL::text,NULL::uuid,NULL::uuid,NULL::text,0,NULL::text
        FROM brickvault.current_placement_stock p JOIN brickvault.purchases buy ON buy.id=p.purchase_id
        JOIN brickvault.deliveries d ON d.id=p.delivery_id JOIN brickvault.locations l ON l.id=p.location_id
        LEFT JOIN brickvault.catalog c ON c.id=p.catalog_id AND c.revision=p.catalog_revision AND c.license IN ('operator-owned','permitted')
        LEFT JOIN brickvault.position_set_contents setinfo ON setinfo.position_id=p.id
        LEFT JOIN brickvault.current_buyer_reservation_totals res ON res.position_id=p.id
        LEFT JOIN brickvault.current_position_quarantine q ON q.position_id=p.id
        LEFT JOIN brickvault.financial_position_basis basis ON basis.position_id=p.id
        WHERE p.quantity>0 ORDER BY buy.currency,p.purchase_id,p.delivery_id,p.id
        """,
        ["purchase_id","purchase_reference","delivery_id","delivery_reference","position_id","origin_placement_id","location_id","location_code",
         "catalog_id","catalog_revision","catalog_details_available","item_type","item_number","variant","color_id","color_state","condition","completeness","includes_box","includes_instructions",
         "bin_units","offer_backed_units","build_hold_units","buyer_reserved_in_bins","quarantined_units",
         "known_item_basis_minor","known_landed_adjustment_minor","landed_coverage_complete","item_cost_precision","known_basis_units",
         "origin","opening_run_id","opening_inventory_id","finished_inspection_version","inspected_stock_revision",
         "observed_units","inspection_assessment","review_required","inspection_current","finished_state","finished_disposition_id","finished_loss_id",
         "finished_tote_code","finished_custody_units","finished_parcel_label"],
        ["bin_units","offer_backed_units","build_hold_units","buyer_reserved_in_bins","quarantined_units","known_item_basis_minor",
         "known_landed_adjustment_minor","known_basis_units","finished_custody_units"]);

    private static readonly string[] OrderAmounts = ["known_merchandise","known_seller_revenue","known_discount","known_fees",
        "known_postage","known_refund","known_cost_of_goods","known_pass_through","known_contribution","realized_profit",
        "shipped_units","returned_units","known_basis_units"];

    internal async Task<IResult> Download(string scope, DateOnly? from, DateOnly? through, CancellationToken token)
    {
        StockExport? selection = scope switch
        {
            "offers" => Offers, "offer-backing" => Backing, "positions" => Positions, "receipt-layers" => Receipts, "orders" => null,
            _ => throw new Fault(400,"invalid_export_scope","Choose an available export.")
        };
        if (scope == "orders" ? from is null || through is null || from > through : from.HasValue || through.HasValue)
            throw new Fault(400,"invalid_export_dates","Use both effective dates for order financials. Stock exports use the current snapshot.");

        // A completed file and its control rows are served together. A cancelled request or database
        // failure disposes the private temporary file; generating a large stock export stays bounded in memory.
        var options = new FileStreamOptions { Mode=FileMode.CreateNew, Access=FileAccess.ReadWrite, Share=FileShare.None,
            Options=FileOptions.Asynchronous | FileOptions.DeleteOnClose | FileOptions.SequentialScan };
        if (!OperatingSystem.IsWindows()) options.UnixCreateMode=UnixFileMode.UserRead | UnixFileMode.UserWrite;
        var file=new FileStream(Path.Combine(Path.GetTempPath(),Path.GetRandomFileName()),options);
        try
        {
            DateTime at;
            await using (var writer=new StreamWriter(file,new UTF8Encoding(false),65536,leaveOpen:true) {NewLine="\r\n"})
            {
                if (selection is null)
                {
                    var report=await new FinancialReports(db).ReadOrderTotals(from!.Value,through!.Value,token);
                    at=report.AsOf;
                    var csv=new ReconciledCsv(writer,scope,at,from,through,["order_id",..OrderAmounts,"missing_evidence"],OrderAmounts);
                    await csv.Header(token);
                    foreach (var order in report.OrderTotals)
                        await csv.Detail(order.Currency,[order.OrderId,order.KnownMerchandise,order.KnownSellerRevenue,
                            order.KnownDiscount,order.KnownFees,order.KnownPostage,order.KnownRefund,order.KnownCostOfGoods,
                            order.KnownPassThrough,order.KnownContribution,order.Missing.Count==0 ? order.KnownContribution : null,
                            order.ShippedQuantity,order.ReturnedQuantity,order.KnownBasisQuantity,string.Join("|",order.Missing)],token);
                    await csv.Finish(token);
                }
                else at=await WriteStock(writer,scope,selection,token);
            }
            file.Position=0;
            string stamp=at.ToUniversalTime().ToString("yyyyMMddTHHmmssZ",CultureInfo.InvariantCulture);
            return Results.File(file,"text/csv; charset=utf-8",$"brickvault-{scope}-{stamp}.csv");
        }
        catch { await file.DisposeAsync(); throw; }
    }

    private async Task<DateTime> WriteStock(StreamWriter writer,string scope,StockExport selected,CancellationToken token)
    {
        await using var conn=await db.OpenConnectionAsync(token);
        await using var tx=await conn.BeginTransactionAsync(IsolationLevel.RepeatableRead,token);
        await Migration.CheckWithin(conn,tx,token);
        await using var clock=Query(conn,tx,"SELECT transaction_timestamp()");
        var at=(DateTime)(await clock.ExecuteScalarAsync(token))!;
        var csv=new ReconciledCsv(writer,scope,at,null,null,selected.Columns,selected.Additive);
        await csv.Header(token);
        await using (var cmd=Query(conn,tx,selected.Sql))
        await using (var reader=await cmd.ExecuteReaderAsync(token))
        {
            int scale=scope=="offers" ? Array.IndexOf(selected.Columns,"price_scale_recorded") : -1;
            int value=scope=="offers" ? Array.IndexOf(selected.Columns,"known_draft_value_minor") : -1;
            while (await reader.ReadAsync(token))
            {
                var currency=reader.GetString(0);
                var cells=new object?[reader.FieldCount-1];
                for (int i=0;i<cells.Length;i++) cells[i]=reader.IsDBNull(i+1) ? null : reader.GetValue(i+1);
                if (scale>=0 && !OfferPriceScale.CanInterpret(currency,(bool)cells[scale]!)) cells[value]=null;
                await csv.Detail(currency,cells,token);
            }
        }
        if (scope == "positions")
        {
            await foreach (var row in OpeningValuation.Read(conn, tx, token, storage: true))
                await row.WriteBin(csv, token);
            await BuildProjects.ExportFinishedPositions(conn, tx, csv, token);
        }
        await csv.Finish(token);
        await tx.CommitAsync(token);
        return at;
    }
}
