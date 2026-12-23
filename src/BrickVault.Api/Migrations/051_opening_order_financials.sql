-- Report the financial event at handoff, even if its dispatch is still
-- pending or it predates simulator dispatch for opening parcels. Keep the
-- one carrier charge separate from the potentially many constituent packs.
CREATE VIEW brickvault.financial_order_handoffs AS
SELECT e.id,e.order_id,e.order_revision,e.revision,e.recorded_at,e.parcel_id,h.document_id
FROM brickvault.fulfillment_events e
LEFT JOIN brickvault.fulfillment_handoff_shipping h ON h.handoff_id=e.id AND h.opening_handoff_id IS NULL
WHERE e.kind='handoff'
UNION ALL
SELECT id,remote_order,order_revision,version,recorded_at,parcel_id,document_id
FROM brickvault.opening_handoffs;

-- The opening identifies a position and original slots but does not
-- establish a supplier purchase, delivery or V2 offer. Preserve the sealed
-- item's own cost currency independently from sale and postage currencies.
CREATE VIEW brickvault.financial_order_custody AS
SELECT m.id,m.order_id,m.order_revision,m.purchase_id,m.delivery_id,m.position_id,m.parcel_id,m.inventory_id,
       m.offer_id,m.currency::text,m.recorded_at,m.quantity,m.basis_slots,m.shipped,m.item_cost_minor,
       m.basis_mode,m.fifo_evidence,m.raw_item_cost_minor,m.item_cost_precision,m.custody_revision
FROM brickvault.financial_custody m
UNION ALL
SELECT l.pack_id,l.remote_order,l.order_revision,NULL::uuid,NULL::uuid,l.position_id,l.parcel_id,s.listing::bigint,
       NULL::uuid,p.currency,l.recorded_at,l.quantity,l.slots,true,l.cost_minor,
       'opening',NULL,l.cost_minor,'opening-declaration',h.version
FROM brickvault.opening_handoff_lines l
JOIN brickvault.opening_handoffs h ON h.id=l.handoff_id
JOIN brickvault.opening_stock_scopes s ON (s.run_id,s.position_id)=(l.run_id,l.position_id)
JOIN brickvault.opening_position_custody p ON (p.run_id,p.position_id)=(l.run_id,l.position_id);

REVOKE ALL ON brickvault.financial_order_handoffs,brickvault.financial_order_custody FROM PUBLIC;
