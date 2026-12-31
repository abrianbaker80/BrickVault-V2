using Npgsql;
using static BrickVault.Api.Database;
using static BrickVault.Api.FinancialMoney;

namespace BrickVault.Api;

internal sealed partial class FinancialReports
{
    private static async Task<List<FinancialFact>> PurchaseFacts(NpgsqlConnection c, NpgsqlTransaction tx,
        DateTime start, DateTime end, CancellationToken token)
    {
        var facts = await Rows(c, tx, """
            SELECT delivery_id,purchase_id,quantity,item_cost_minor,currency,original_receipt_at,raw_item_cost_minor,item_cost_precision
            FROM brickvault.financial_supplier_layers WHERE original_receipt_at >= $1 AND original_receipt_at < $2
            """, r => new FinancialFact("supplier-item-cost","acquisition",r.GetDateTime(5),"receipt-recorded",
                r.GetString(4),Receipt(Optional<decimal>(r,3),r.GetString(4)),r.GetGuid(0),"Original supplier receipt",
                PurchaseId:r.GetGuid(1),DeliveryId:r.GetGuid(0),Quantity:r.GetInt32(2),
                RecordedMinor:Optional<decimal>(r,6),AmountPrecision:r.GetString(7)), token,start,end);
        facts.AddRange(await Rows(c, tx, """
            SELECT i.id,i.purchase_id,i.currency,i.component_kind,i.amount_minor,i.source,i.effective_at,i.raw_amount_minor,i.amount_precision,i.effective_date IS NOT NULL
            FROM brickvault.financial_invoice_components i
            WHERE i.effective_at >= $1 AND i.effective_at < $2
            """, r => new FinancialFact("supplier-"+r.GetString(3), "acquisition", r.GetDateTime(6),
                    r.GetBoolean(9) ? "invoice-effective-date" : "invoice-recorded", r.GetString(2), Receipt(Optional<int>(r,4),r.GetString(2)),
                    r.GetGuid(0),r.GetString(5),PurchaseId:r.GetGuid(1),
                    RecordedMinor:Optional<int>(r,7),AmountPrecision:r.GetString(8)),token,start,end));
        facts.AddRange(await Rows(c, tx, """
            SELECT a.allocation_id,a.component_id,a.purchase_id,a.delivery_id,a.currency,a.amount_minor,a.evidence,a.effective_at,a.quantity
            FROM brickvault.financial_component_allocations a WHERE a.effective_at >= $1 AND a.effective_at < $2
            """,r=>new FinancialFact("supplier-component-allocation","basis-transfer",r.GetDateTime(7),"invoice-adjustment",
                r.GetString(4),Receipt(Optional<int>(r,5),r.GetString(4)),r.GetGuid(0),r.GetString(6),r.GetGuid(1).ToString(),
                PurchaseId:r.GetGuid(2),DeliveryId:r.GetGuid(3),Quantity:r.GetInt32(8)),token,start,end));
        facts.AddRange(await Rows(c, tx, """
            SELECT i.id,i.purchase_id,i.currency,i.amount_minor-coalesce(assigned.amount,0) residual,i.effective_at,i.effective_date IS NOT NULL
            FROM brickvault.financial_invoice_components i LEFT JOIN LATERAL (
                SELECT sum(a.amount_minor) amount FROM brickvault.financial_component_allocations a
                WHERE a.component_id=i.id AND a.effective_at<$2
            ) assigned ON true
            WHERE i.effective_at >= $1 AND i.effective_at < $2
              AND (i.amount_minor IS NULL OR i.amount_minor<>coalesce(assigned.amount,0))
            """,r=>new FinancialFact("supplier-component-unassigned","unallocated",r.GetDateTime(4),r.GetBoolean(5) ? "invoice-effective-date" : "invoice-recorded",
                r.GetString(2),Receipt(Optional<long>(r,3),r.GetString(2)),r.GetGuid(0),"Invoice amount awaiting attribution to an original receipt",
                PurchaseId:r.GetGuid(1)),token,start,end));
        facts.AddRange(await Rows(c, tx, """
            SELECT a.allocation_id,a.transformation_id,a.purchase_id,a.source_delivery_id,a.currency,
                a.residual_minor,a.unresolved_minor,a.effective_at
            FROM brickvault.financial_transform_adjustments a
            WHERE a.effective_at >= $1 AND a.effective_at < $2
              AND (a.residual_minor<>0 OR a.unresolved_minor IS NOT NULL)
            """,r=>new FinancialFact("supplier-transformation-residual",r.IsDBNull(6) ? "basis-transfer" : "unallocated",
                r.GetDateTime(7),"transformation-adjustment",r.GetString(4),Receipt(Optional<long>(r,6) ?? Optional<long>(r,5),r.GetString(4)),
                r.GetGuid(0),r.IsDBNull(6) ? "Share assigned to the documented transformation residual" : "Transformation source has no usable monetary allocation weights",
                r.GetGuid(1).ToString(),PurchaseId:r.GetGuid(2),DeliveryId:r.GetGuid(3)),token,start,end));
        facts.AddRange(await Rows(c, tx, """
            SELECT p.id,p.purchase_id,p.source_delivery_id,p.source_position_id,p.quantity,p.basis_slots::text,
                p.source_item_cost_minor,p.residual_item_cost_minor,a.occurred_at,b.currency,precision.item_cost_precision
            FROM brickvault.stock_part_outs p JOIN brickvault.audit a USING(command_id)
            JOIN brickvault.purchases b ON b.id=p.purchase_id
            JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=p.source_delivery_id
            WHERE a.occurred_at >= $1 AND a.occurred_at < $2
            """, r => new FinancialFact("part-out-source","basis-transfer",r.GetDateTime(8),"transformation-recorded",
                r.GetString(9),Receipt(KnownMinor(r,6,10),r.GetString(9)),r.GetGuid(0),"Assigned source slots at part-out",
                PurchaseId:r.GetGuid(1),DeliveryId:r.GetGuid(2),PositionId:r.GetGuid(3),Quantity:r.GetInt32(4),Slots:r.GetString(5),
                RecordedMinor:Optional<decimal>(r,6),AmountPrecision:r.GetString(10)),
            token,start,end));
        facts.AddRange(await Rows(c, tx, """
            SELECT p.id,o.line_id,p.purchase_id,o.delivery_id,o.position_id,o.quantity,o.item_cost_minor,
                a.occurred_at,b.currency,o.disposition,precision.item_cost_precision
            FROM brickvault.stock_part_outs p JOIN brickvault.stock_part_out_outputs o ON o.part_out_id=p.id
            JOIN brickvault.audit a ON a.command_id=p.command_id JOIN brickvault.purchases b ON b.id=p.purchase_id
            JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=o.delivery_id
            WHERE a.occurred_at >= $1 AND a.occurred_at < $2
            UNION ALL
            SELECT p.id,p.id,p.purchase_id,p.source_delivery_id,NULL,NULL,p.residual_item_cost_minor,a.occurred_at,b.currency,'residual',precision.item_cost_precision
            FROM brickvault.stock_part_outs p JOIN brickvault.audit a ON a.command_id=p.command_id
            JOIN brickvault.purchases b ON b.id=p.purchase_id
            JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=p.source_delivery_id
            WHERE a.occurred_at >= $1 AND a.occurred_at < $2
            """, r => new FinancialFact("part-out-"+r.GetString(9),"basis-transfer",r.GetDateTime(7),"transformation-recorded",
                r.GetString(8),Receipt(KnownMinor(r,6,10),r.GetString(8)),r.GetGuid(1),"Documented source-basis allocation",
                r.GetGuid(0).ToString(),PurchaseId:r.GetGuid(2),DeliveryId:r.GetGuid(3),PositionId:Optional<Guid>(r,4),
                Quantity:Optional<int>(r,5),RecordedMinor:Optional<decimal>(r,6),AmountPrecision:r.GetString(10)),token,start,end));
        facts.AddRange(await Rows(c,tx,"""
            SELECT l.id,l.purchase_id,l.delivery_id,l.position_id,l.lost_quantity,l.allocated_item_cost_minor,a.occurred_at,
                p.currency,b.basis_slots::text,precision.item_cost_precision
            FROM brickvault.stock_loss_postings l JOIN brickvault.audit a USING(command_id)
            JOIN brickvault.purchases p ON p.id=l.purchase_id JOIN brickvault.original_stock_loss_basis b ON b.loss_id=l.id
            JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=l.delivery_id
            WHERE a.occurred_at >= $1 AND a.occurred_at < $2
            UNION ALL
            SELECT r.id,r.purchase_id,l.delivery_id,r.result_position_id,r.saleable_quantity+r.quarantine_quantity,
                -r.restored_item_cost_minor,a.occurred_at,p.currency,
                (SELECT range_agg(s.basis_slots)::text FROM brickvault.stock_loss_recovery_allocations s WHERE s.recovery_id=r.id),precision.item_cost_precision
            FROM brickvault.stock_loss_recoveries r JOIN brickvault.stock_loss_postings l ON l.id=r.loss_id
            JOIN brickvault.audit a ON a.command_id=r.command_id JOIN brickvault.purchases p ON p.id=r.purchase_id
            JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=l.delivery_id
            WHERE a.occurred_at >= $1 AND a.occurred_at < $2
            """,r=>new FinancialFact("stock-basis-adjustment","basis-transfer",r.GetDateTime(6),"stock-adjustment-recorded",
                r.GetString(7),Receipt(KnownMinor(r,5,9),r.GetString(7)),r.GetGuid(0),"Recorded stock loss or associated recovery of original slots",
                PurchaseId:r.GetGuid(1),DeliveryId:r.GetGuid(2),PositionId:r.GetGuid(3),Quantity:r.GetInt32(4),Slots:String(r,8),
                RecordedMinor:Optional<decimal>(r,5),AmountPrecision:r.GetString(9)),
                token,start,end));
        facts.AddRange(await Rows(c,tx,"""
            SELECT f.repair_id,d.purchase_id,d.id,f.quantity,f.source_item_cost_minor,p.currency,a.occurred_at,
                precision.item_cost_precision,f.basis_slots::text,'figure-input',r.output_delivery_id
            FROM brickvault.figure_consumption f JOIN brickvault.figure_repairs r ON r.id=f.repair_id
            JOIN brickvault.audit a ON a.command_id=r.command_id JOIN brickvault.deliveries d ON d.id=f.source_delivery_id
            JOIN brickvault.purchases p ON p.id=d.purchase_id
            JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=d.id
            WHERE a.occurred_at >= $1 AND a.occurred_at < $2
            UNION ALL
            SELECT r.id,d.purchase_id,d.id,1,d.item_cost_minor,p.currency,a.occurred_at,
                precision.item_cost_precision,NULL,'figure-output',r.bag_delivery_id
            FROM brickvault.figure_repairs r JOIN brickvault.audit a ON a.command_id=r.command_id
            JOIN brickvault.deliveries d ON d.id=r.output_delivery_id JOIN brickvault.purchases p ON p.id=d.purchase_id
            JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=d.id
            WHERE a.occurred_at >= $1 AND a.occurred_at < $2
            """,r=>new FinancialFact(r.GetString(9),"basis-transfer",r.GetDateTime(6),"transformation-recorded",
                r.GetString(5),Receipt(KnownMinor(r,4,7),r.GetString(5)),r.GetGuid(0),
                r.IsDBNull(8) ? "Completed figure from inspected bag" : "Receipt slots used in figure repair",
                r.GetGuid(10).ToString(),PurchaseId:r.GetGuid(1),DeliveryId:r.GetGuid(2),Quantity:r.GetInt32(3),
                Slots:String(r,8),RecordedMinor:Optional<decimal>(r,4),AmountPrecision:r.GetString(7)),token,start,end));
        // The opening declaration moves to the project or finished item on its posting
        // date. It has neither a supplier invoice nor an order allocation.
        facts.AddRange(await Rows(c, tx, """
            SELECT i.command_id,i.project_id,i.position_id,i.listing,i.quantity,i.item_cost,i.currency,
                   a.occurred_at,i.hold_id,i.location_code,i.output_location_id IS NOT NULL
            FROM brickvault.project_opening_consumption_inputs i JOIN brickvault.audit a USING(command_id)
            WHERE a.occurred_at >= $1 AND a.occurred_at < $2
            ORDER BY i.command_id,i.ordinal
            """, r => new FinancialFact(r.GetBoolean(10) ? "finished-opening-material" : "personal-opening-material",
                "basis-transfer",r.GetDateTime(7),
                "transformation-recorded",r.GetString(6),r.GetDecimal(5),r.GetGuid(0),
                $"Opening pieces used from {r.GetString(9)} · Reservation {r.GetGuid(8)}",r.GetGuid(1).ToString(),
                PositionId:r.GetGuid(2),InventoryId:r.GetString(3),Quantity:r.GetInt32(4),
                RecordedMinor:r.GetDecimal(5)*FinancialMoney.Unit(r.GetString(6)),AmountPrecision:"opening-declaration"),
            token,start,end));
        // Later supplier adjustments follow the consumed slots into the personal build or its resale output.
        facts.AddRange(await Rows(c, tx, """
            SELECT i.release_id,u.project_id,d.purchase_id,d.id,i.position_id,i.quantity,
                i.item_cost_minor,a.occurred_at,b.currency,i.basis_slots::text,p.item_cost_precision,o.command_id IS NOT NULL
            FROM brickvault.project_consumption_inputs i JOIN brickvault.project_consumptions u USING(command_id)
            LEFT JOIN brickvault.project_outputs o USING(command_id)
            JOIN brickvault.audit a USING(command_id) JOIN brickvault.deliveries d ON d.id=i.delivery_id
            JOIN brickvault.purchases b ON b.id=d.purchase_id
            JOIN brickvault.financial_receipt_precision p ON p.delivery_id=d.id
            WHERE a.occurred_at >= $1 AND a.occurred_at < $2
            """,r=>new FinancialFact(r.GetBoolean(11) ? "finished-build-material" : "personal-build-material","basis-transfer",r.GetDateTime(7),"transformation-recorded",
                r.GetString(8),Receipt(KnownMinor(r,6,10),r.GetString(8)),r.GetGuid(0),
                r.GetBoolean(11) ? "Checked-out materials transferred to the finished resale item" : "Checked-out materials used in a personal build",
                r.GetGuid(1).ToString(),PurchaseId:r.GetGuid(2),DeliveryId:r.GetGuid(3),PositionId:r.GetGuid(4),
                Quantity:r.GetInt32(5),Slots:r.GetString(9),RecordedMinor:Optional<decimal>(r,6),AmountPrecision:r.GetString(10)),
                token,start,end));
        facts.AddRange(await Rows(c, tx, """
            SELECT l.allocation_id,u.project_id,l.purchase_id,i.delivery_id,i.position_id,i.quantity,
                brickvault.basis_slot_amount(i.basis_slots,l.slot_denominator,l.slot_amount),
                greatest(a.occurred_at,f.effective_at),l.currency,i.basis_slots::text,o.command_id IS NOT NULL
            FROM brickvault.project_consumption_inputs i JOIN brickvault.project_consumptions u USING(command_id)
            LEFT JOIN brickvault.project_outputs o USING(command_id)
            JOIN brickvault.audit a USING(command_id)
            JOIN brickvault.financial_cost_layers l ON l.delivery_id=i.delivery_id
            JOIN brickvault.financial_component_allocations f ON f.allocation_id=l.allocation_id
            WHERE greatest(a.occurred_at,f.effective_at) >= $1 AND greatest(a.occurred_at,f.effective_at) < $2
            """,r=>new FinancialFact(r.GetBoolean(10) ? "finished-build-adjustment" : "personal-build-adjustment","basis-transfer",r.GetDateTime(7),"transformation-adjustment",
                r.GetString(8),Receipt(Optional<decimal>(r,6),r.GetString(8)),r.GetGuid(0),
                r.GetBoolean(10) ? "Supplier adjustment on finished resale materials" : "Supplier adjustment on personal build materials",
                r.GetGuid(1).ToString(),PurchaseId:r.GetGuid(2),DeliveryId:r.GetGuid(3),PositionId:r.GetGuid(4),
                Quantity:r.GetInt32(5),Slots:r.GetString(9)),token,start,end));
        // Keep the posted inputs consumed. A loss moves each original layer out
        // of the finished unit, and its recovery reverses that same layer once.
        facts.AddRange(await Rows(c, tx, """
            SELECT e.command_id,e.loss_id,d.purchase_id,i.delivery_id,e.position_id,i.quantity,
                CASE WHEN e.action='loss' THEN i.item_cost_minor ELSE -i.item_cost_minor END,
                e.recorded_at,b.currency,i.basis_slots::text,p.item_cost_precision,e.action
            FROM brickvault.project_output_dispositions e
            JOIN brickvault.project_consumption_inputs i ON i.command_id=e.position_id
            JOIN brickvault.deliveries d ON d.id=i.delivery_id
            JOIN brickvault.purchases b ON b.id=d.purchase_id
            JOIN brickvault.financial_receipt_precision p ON p.delivery_id=i.delivery_id
            WHERE e.action IN ('loss','recover') AND e.recorded_at >= $1 AND e.recorded_at < $2
            """, r => new FinancialFact(r.GetString(11) == "loss" ? "finished-loss" : "finished-recovery",
                "basis-transfer",r.GetDateTime(7),"stock-adjustment-recorded",r.GetString(8),
                Receipt(KnownMinor(r,6,10),r.GetString(8)),r.GetGuid(0),
                r.GetString(11) == "loss" ? "Finished item loss by source material" : "Restored finished item material basis",
                r.GetGuid(1).ToString(),PurchaseId:r.GetGuid(2),DeliveryId:r.GetGuid(3),PositionId:r.GetGuid(4),
                Quantity:r.GetInt32(5),Slots:r.GetString(9),RecordedMinor:Optional<decimal>(r,6),AmountPrecision:r.GetString(10)),
                token,start,end));
        // The declaration has no purchase, delivery or invoice layers. A loss
        // transfers its exact original amount once, and recovery reverses it.
        facts.AddRange(await Rows(c, tx, """
            SELECT e.command_id,e.loss_id,e.position_id,i.quantity,i.listing,
                CASE WHEN e.action='loss' THEN i.item_cost ELSE -i.item_cost END,
                e.recorded_at,i.currency,e.action,i.hold_id
            FROM brickvault.project_output_dispositions e
            JOIN brickvault.project_opening_consumption_inputs i ON i.command_id=e.position_id
            WHERE e.action IN ('loss','recover') AND e.recorded_at >= $1 AND e.recorded_at < $2
            ORDER BY e.command_id,i.ordinal
            """, r => new FinancialFact(r.GetString(8) == "loss" ? "finished-loss" : "finished-recovery",
                "basis-transfer",r.GetDateTime(6),"stock-adjustment-recorded",r.GetString(7),
                r.GetDecimal(5),r.GetGuid(0),$"Declared opening basis · Reservation {r.GetGuid(9)}",
                r.GetGuid(1).ToString(),PositionId:r.GetGuid(2),InventoryId:r.GetString(4),
                Quantity:r.GetInt32(3),RecordedMinor:r.GetDecimal(5)*FinancialMoney.Unit(r.GetString(7)),
                AmountPrecision:"opening-declaration"),token,start,end));
        // An invoice effective during the loss belongs to that loss from the
        // adjustment date. Components effective after recovery never left stock.
        facts.AddRange(await Rows(c, tx, """
            SELECT e.command_id,e.loss_id,l.purchase_id,i.delivery_id,e.position_id,i.quantity,
                (CASE WHEN e.action='loss' THEN 1 ELSE -1 END) *
                    brickvault.basis_slot_amount(i.basis_slots,l.slot_denominator,l.slot_amount),
                greatest(e.recorded_at,f.effective_at),l.currency,i.basis_slots::text,l.allocation_id
            FROM brickvault.project_output_dispositions e
            JOIN brickvault.project_consumption_inputs i ON i.command_id=e.position_id
            JOIN brickvault.financial_cost_layers l ON l.delivery_id=i.delivery_id
            JOIN brickvault.financial_component_allocations f ON f.allocation_id=l.allocation_id
            LEFT JOIN brickvault.project_output_dispositions recovered
              ON recovered.reference_id=e.loss_id AND recovered.action='recover'
            WHERE e.action IN ('loss','recover')
              AND (recovered.command_id IS NULL OR f.effective_at<=recovered.recorded_at)
              AND greatest(e.recorded_at,f.effective_at) >= $1 AND greatest(e.recorded_at,f.effective_at) < $2
            """, r => new FinancialFact("finished-loss-adjustment","basis-transfer",r.GetDateTime(7),"stock-adjustment-recorded",
                r.GetString(8),Receipt(Optional<decimal>(r,6),r.GetString(8)),r.GetGuid(0),
                "Supplier adjustment on finished loss or recovery · " + r.GetGuid(10),
                r.GetGuid(1).ToString(),PurchaseId:r.GetGuid(2),DeliveryId:r.GetGuid(3),PositionId:r.GetGuid(4),
                Quantity:r.GetInt32(5),Slots:r.GetString(9)),token,start,end));
        return facts;
    }

    private static decimal? KnownMinor(NpgsqlDataReader row,int amount,int precision) =>
        ReceiptPrecision.Known(row.GetString(precision)) ? Optional<decimal>(row,amount) : null;

    private static Task<List<FinancialInventoryPosition>> Inventory(NpgsqlConnection c, NpgsqlTransaction tx,
        CancellationToken token) => Rows(c, tx, """
        SELECT purchase_id,delivery_id,reference,currency,original_quantity,original_item_cost_minor,open_quantity,
            remaining_item_cost_minor,remaining_landed_adjustment_minor,known_lost_adjustment_minor,
            unallocated_transform_adjustment_minor,landed_coverage_complete,source_delivery_id,
            raw_item_cost_minor,item_cost_precision,root_delivery_id,known_basis_units
        FROM brickvault.financial_receipt_basis ORDER BY purchase_id,delivery_id
        """, r =>
        {
            var currency=r.GetString(3);
            return new FinancialInventoryPosition(r.GetGuid(0),r.GetGuid(1),r.GetString(2),currency,r.GetInt32(4),r.GetInt32(6),
                Receipt(Optional<decimal>(r,5),currency),Receipt(Optional<decimal>(r,7),currency),Receipt(Optional<long>(r,8),currency),
                Receipt(Optional<long>(r,9),currency),Receipt(Optional<long>(r,10),currency),r.GetBoolean(11),Optional<Guid>(r,12),
                Optional<decimal>(r,13),r.GetString(14),r.GetGuid(15),r.GetInt32(16));
        },token);

    private static async Task<List<FinancialEstimate>> Estimates(NpgsqlConnection c, NpgsqlTransaction tx, CancellationToken token)
    {
        var rows = await Rows(c,tx,"""
            SELECT o.currency,o.price_scale_verified,o.unit_price_minor,sum(b.quantity)
            FROM brickvault.current_offer_backing b JOIN brickvault.offers o ON o.id=b.offer_id
            WHERE b.quantity>0 GROUP BY o.currency,o.price_scale_verified,o.unit_price_minor
            """,r=>(Currency:r.GetString(0),Verified:OfferPriceScale.CanInterpret(r.GetString(0),r.GetBoolean(1)),
                Price:r.GetInt32(2),Quantity:r.GetInt64(3)),token);
        return rows.GroupBy(row=>row.Currency).OrderBy(group=>group.Key)
            .Select(group=>new FinancialEstimate(group.Key, Known(group.Where(row=>row.Verified)
                .Select(row=>(decimal?)row.Price*row.Quantity/Unit(row.Currency))),
                checked((int)group.Sum(row=>row.Quantity)),
                checked((int)group.Where(row=>!row.Verified).Sum(row=>row.Quantity)))).ToList();
    }
}
