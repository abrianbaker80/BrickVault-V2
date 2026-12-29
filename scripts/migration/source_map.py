"""V1 source register. Only the explicitly projected columns can enter staging."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Source:
    key: tuple[str, ...]
    disposition: str
    reason: str


SOURCES: dict[str, Source] = {}


def register(disposition, reason, pairs):
    for token in pairs.split():
        name, keys = token.split("/")
        if name in SOURCES:
            raise ValueError("duplicate source declaration")
        SOURCES[name] = Source(tuple(keys.split(",")), disposition, reason)


register("stage", "catalog and placement identities", """
    parts/part_id colors/color_id sets/set_id minifigs/minifig_id
    color_mappings/mapping_id build_projects/build_project_id
    locations/location_id inventory_items/inventory_id
    inventory_locations/inventory_location_id reserved_inventory/reservation_id
""")
register("stage", "obligations and custody evidence", """
    orders/order_id order_items/order_item_id order_item_allocations/allocation_id
    order_item_shortages/shortage_id pending_minifigures/pending_id
""")
register("stage", "effect evidence only, never dispatch", """
    inventory_workbench_operations/operation_id inventory_mutation_requests/request_id
    sync_queue/queue_id order_fulfillment_steps/step_id
    inventory_sync_acknowledgements/acknowledgement_id
    client_inventory/journal_id client_workbench/journal_id
""")
register("archive", "verify against immutable schema and migration history", """
    schema_migrations/migration_id schema_baselines/baseline_id
""")
register("archive", "retain source audit and review trail under restricted access", """
    capture_telemetry/capture_telemetry_id inventory_events/event_id order_events/event_id
    physical_count_corrections/correction_id personal_collection_sync_log/sync_log_id
    bricklink_api_budget_events/event_id bricklink_api_daily_usage/usage_date
    bricklink_daily_budget_alerts/alert_id sync_review_snapshots/snapshot_id
    sync_review_snapshot_items/snapshot_item_id sync_queue_reviews/review_id
    sync_queue_legacy_update_reviews/review_id order_fulfillment_reviews/review_id
    legacy_inventory_mutation_review_previews/review_id
    legacy_inventory_mutation_resolutions/resolution_id
    minifig_review_snapshots/snapshot_id minifig_intake_reviews/review_id
""")
register("archive", "retain research and reference history without importing jobs", """
    pab_opportunity_queue/queue_id pab_price_history/history_id
    pab_seed_runs/run_id pab_seed_items/seed_item_id pab_seed_moc_metadata/moc_seed_id
    pab_seed_set_metadata/set_seed_id pab_candidate_runs/candidate_run_id
    pab_candidate_elements/candidate_id pab_arbitrage_auto_runs/auto_run_id
    pab_scoring_config/config_id pab_opportunity_scores/score_id pab_oos_watchlist/watch_id
    pab_restock_alerts/alert_id pab_job_runs/job_run_id pab_watchlist_market_state/watch_id,locale
    partout_analyses/analysis_id partout_parts/partout_part_id market_snapshots/snapshot_id
""")
register("exclude", "regenerate derived data only after qualification", """
    brickeconomy_cache/cache_id bricklink_price_cache/cache_id
    bricklink_response_cache/cache_key sellthrough_metrics/metric_id
    build_availability_revisions/part_id,color_id
""")
register("decision", "reconcile financial history and open external effects", """
    accounting_external_events/accounting_event_id
    paypal_webhook_events/webhook_event_row_id stripe_webhook_events/webhook_event_row_id
    order_reservation_overrides/override_id
    ingest_jobs/job_id ingest_job_items/job_item_id
""")
register("stage", "prior price and operation evidence only, never dispatch", """
    price_history/price_history_id smart_pricing_history/smart_pricing_history_id
    bricklink_store_inventory_cache/bl_inventory_id inventory_repricing_jobs/job_id
    inventory_workbench_operation_rows/row_id bricklink_notification_events/notification_event_row_id
""")
register("decision", "validate reference coverage, build and storage policies", """
    categories/category_id category_height_rules/category_id category_packing_ratios/category_id
    part_colors/part_color_id lego_elements/element_id location_code_aliases/alias_id
    location_color_preferences/location_id,color_id location_part_color_locks/location_id
    build_missing_parts_wishlist/wishlist_id build_parts/build_part_id
    personal_collection_minifigs/pc_minifig_id personal_collection_sets/pc_set_id
""")
register("decision", "review settings privately, never copy credentials", """
    app_settings/setting_key user_preferences/id
""")

# Client streams must be accounted for even when empty. An absent branch
# extension is distinct from a present table with zero acknowledgements.
CLIENTS = {"client_inventory", "client_workbench"}
OPTIONAL = {"inventory_sync_acknowledgements"}
