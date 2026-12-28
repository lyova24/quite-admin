"""Exercise exactly the same public contracts as the other built-in adapters."""

# ruff: noqa: F401

# Re-exported tests retain their parameterizations; fixtures come from this directory.
from tests.test_adapter_safety import (
    test_does_not_assign_model_attributes_or_primary_keys,
    test_null_and_large_integer_round_trip,
    test_rejects_unsafe_queries_before_data_access,
    test_requires_exact_complete_primary_keys,
    test_search_values_are_bound_literals,
)
from tests.test_adapters import (
    test_database_projection_preserves_scalar_types_without_a_primary_key,
    test_discovery_crud_search_pagination_and_rollback,
    test_filter_values_are_bound,
    test_literal_search_wildcards,
    test_rejects_filter_operators_and_column_expressions,
    test_search_key_unions_text_matches_before_counting_and_pagination,
    test_service_adapter_keeps_writes_behind_business_rules,
    test_text_filter_contract_is_literal_and_case_insensitive,
    test_typed_filters_and_projection,
)
from tests.test_aggregates import (
    test_aggregate_limits_groups_by_size_then_value,
    test_aggregate_preserves_empty_null_and_large_numeric_values,
    test_aggregate_respects_related_filters_and_nullable_foreign_keys,
    test_aggregate_uses_the_entire_filtered_selection,
    test_aggregate_validates_fields_and_query,
)
from tests.test_batch_relations import (
    test_batched_relationships_match_individual_reads_and_report_truncation,
)
from tests.test_concurrency import test_checked_write_contract
from tests.test_diagram import (
    test_schema_uses_metadata_with_visible_fields_and_expandable_junctions,
)
from tests.test_input_fields import test_input_fields_use_native_schema_and_never_expose_secrets
from tests.test_model_handlers import test_model_schemas_handlers_and_native_checked_updates
from tests.test_numeric_limits import (
    test_integer_overflow_returns_validation_errors_and_keeps_storage_usable,
)
from tests.test_pagination import (
    test_cursor_navigation_is_signed_filter_bound_and_permission_checked,
    test_keyset_pages_match_filtered_order_and_support_previous_pages,
    test_offset_slice_looks_ahead_and_exact_pages_keep_their_totals,
)
from tests.test_read_limits import (
    test_admin_limits_queued_reads_and_releases_slots_after_timeouts,
    test_delegating_adapter_keeps_native_windows_without_bypassing_read_policies,
)
from tests.test_relation_labels import test_form_restores_selected_labels_in_projected_batches
from tests.test_relations import (
    test_checked_relationship_changes_are_atomic,
    test_create_with_forward_and_collection_relationships,
    test_inline_relationship_fields_share_the_record_save,
    test_read_only_users_can_filter_by_related_records,
    test_related_filter_lookup_matches_visible_ids_and_searchable_labels,
    test_related_filters_count_before_pagination_and_combine_with_scalars,
    test_related_queries_share_filter_sort_and_projection_contract,
    test_relationship_contract_and_atomic_rollback,
    test_searchable_picker_pagination_and_permissions,
)
