"""Where the validator must report each fault of test_validate_faults.py.

Each line has the check, the number of the export among those given, and the
place in it: a file, a line of a file, or a record by its name in the scene.
"""

_TEXT = """
no_bag_declaration
    bag-files 0 bagit.txt
    bag-valid 0 bagit.txt
no_payload_manifest
    bag-files 0 manifest-sha512.txt
    bag-valid 0 manifest-sha512.txt
payload_file_in_no_manifest
    bag-valid 0 data/tree.jsonl
changed_tag_file
    bag-checksum 0 bag-info.txt
changed_content
    bag-checksum 0 data/ocfl/quote/v1/content/見積書.txt
    content-corrupt 0 quote_1
    ocfl-valid 0 data/ocfl/quote/v1/content/見積書.txt
tag_manifest_leaves_out_bag_info
    bag-files 0 tagmanifest-sha512.txt
other_file_in_data
    bag-files 0 data/notes.txt
fetch_file
    bag-files 0 fetch.txt
symbolic_link
    bag-files 0 data/records/link.jsonl
context_with_other_line_ends
    bag-context 0 data/context.jsonld
bag_info_disagrees
    bag-info 0 bag-info.txt
bag_info_repeats_a_label
    bag-info 0 bag-info.txt
bag_info_with_a_value_on_two_lines
    bag-info 0 bag-info.txt
bag_info_label_in_lowercase
    bag-info 0 bag-info.txt
payload_oxum_is_wrong
    bag-valid 0 bag-info.txt
other_file_with_a_percent_sign
    bag-files 0 data/50%.txt
tag_manifest_lists_itself
    bag-valid 0 tagmanifest-sha512.txt
manifest_with_another_member
    manifest-schema 0 data/manifest.json
manifest_time_that_does_not_exist
    manifest-schema 0 data/manifest.json
manifest_repeats_a_name
    manifest-schema 0 data/manifest.json
byte_order_mark
    record-json 0 data/records/source.jsonl:1
no_line_feed_at_the_end
    record-json 0 data/records/source.jsonl:1
blank_line
    record-json 0 data/records/source.jsonl:2
carriage_return
    record-json 0 data/records/source.jsonl:1
record_without_a_member
    record-schema 1 decision (data/records/decision.jsonl:1)
record_time_that_does_not_exist
    record-schema 1 decision (data/records/decision.jsonl:1)
count_is_wrong
    record-count 1 data/records/decision.jsonl
record_of_another_cell
    record-cell 1 decision
record_twice_in_an_export
    record-id-unique 1 decision
record_line_twice_in_a_file
    record-count 1 data/records/decision.jsonl
    record-id-unique 1 decision
    tree-seq 1 decision
record_again_in_a_later_export
    record-id-unique 1 tanaka
cell_id_of_version_5
    id-version 0 data/manifest.json
event_from_a_source_with_version_7
    id-version 0 event
tombstone_for_a_deletion_request_with_version_5
    id-version 0 tombstone
document_with_the_name_of_another
    id-name 0 document
pointer_with_an_ocfl_version
    record-schema 0 quote_1 (data/records/version.jsonl:1)
record_written_with_the_label_withdrawn
    record-schema 0 decision (data/records/decision.jsonl:1)
edge_to_itself
    edge-ends 0 edge
record_with_a_cell_id_of_version_5
    id-version 1 decision
    record-cell 1 decision
person_named_by_the_second_identifier
    id-name 0 person
actor_that_does_not_exist
    reference-found 0 event
event_names_a_later_version
    reference-found 0 event
    reference-order 0 event
event_in_a_later_export_names_nothing
    reference-found 1 event
actor_is_a_document
    reference-type 0 event
event_approves_a_person
    reference-type 0 event
manifest_names_a_later_person
    reference-found 0 data/manifest.json
    reference-order 0 data/manifest.json
manifest_of_a_filtered_export_names_a_later_person
    reference-order 0 data/manifest.json
event_before_its_actor
    reference-order 0 sent
event_before_its_actor_in_a_filtered_export
    reference-order 0 sent
decision_cites_itself
    reference-order 0 decision
filter_leaves_out_a_document
    filter-parent 0 prices_1
document_in_a_later_export_than_its_version
    filter-parent 0 prices_1
    reference-order 0 prices_1
tree_line_with_another_member
    tree-schema 0 data/tree.jsonl:2
two_records_with_one_seq
    tree-seq 0 decision
seq_after_the_last_position
    tree-omitted 0 data/manifest.json
    tree-seq 0 sent
seq_before_the_base
    tree-omitted 1 data/manifest.json
    tree-seq 1 quote_2
record_is_missing
    tree-omitted 0 data/manifest.json
record_left_out_with_no_filter
    tree-omitted 0 data/manifest.json
tree_line_is_missing
    tree-lines 0 data/tree.jsonl
tree_line_for_a_record_in_the_export
    tree-lines 0 data/tree.jsonl:1
two_tree_lines_in_place_of_their_parent
    tree-lines 0 data/tree.jsonl:2
tree_lines_in_another_order
    tree-lines 0 data/tree.jsonl:1
record_changed
    tree-root 0 data/manifest.json
tree_line_with_another_hash
    tree-root 0 data/manifest.json
root_is_another
    tree-root 0 data/manifest.json
full_export_with_a_base
    manifest-schema 0 data/manifest.json
    tree-base 0 data/manifest.json
    tree-seq 0 source
base_is_higher_than_the_size
    tree-base 1 data/manifest.json
    tree-seq 1 decision
    tree-seq 1 edge
    tree-seq 1 quote_2
    tree-seq 1 sent
base_is_higher_than_the_size_of_an_export_alone
    tree-base 0 data/manifest.json
later_export_starts_too_late
    tree-base 1 data/manifest.json
later_export_starts_too_early
    record-id-unique 1 event
    tree-base 1 data/manifest.json
    tree-seq 1 event
cell_changed_a_record_after_the_first_export
    tree-base 1 data/manifest.json
label_set_and_unset
    relabel-names 0 event
relabel_gives_a_person_a_hold
    relabel-target 0 event
relabel_withdraws_a_version
    relabel-target 0 event
relabel_withdraws_a_relabeled_event
    relabel-target 0 again
relabel_withdraws_an_embedded_event
    relabel-target 0 again
relabel_withdraws_a_record_of_an_earlier_export
    relabel-target 1 event
relabel_targets_itself
    reference-order 0 relabeled
relabel_targets_a_later_record
    reference-order 0 event
tombstone_before_its_target
    reference-order 0 tombstone
tombstone_for_a_fingerprint
    tombstone-target 0 tombstone
tombstone_for_a_file_in_the_source_system
    tombstone-target 0 tombstone
two_tombstones_with_one_method
    tombstone-target 0 second
two_tombstones_with_one_method_for_a_version_left_out
    tombstone-target 0 second
second_tombstone_with_one_method_in_a_later_export
    tombstone-target 1 second
content_destroyed_under_a_hold
    tombstone-hold 0 tombstone
content_destroyed_under_a_hold_and_another_label
    tombstone-hold 0 tombstone
policy_destroyed_content_under_a_hold
    tombstone-hold 0 tombstone
policy_destroyed_content_under_a_hold_of_its_document
    tombstone-hold 0 tombstone
tombstone_names_another_policy
    tombstone-policy 0 tombstone
tombstone_for_a_version_with_no_policy
    tombstone-policy 0 tombstone
content_destroyed_too_early
    tombstone-early 0 tombstone
content_destroyed_too_early_and_recorded_in_time
    tombstone-early 0 tombstone
content_destroyed_a_nanosecond_before_a_time_in_another_zone
    tombstone-early 0 tombstone
two_exports_with_one_id
    series-links 1 data/manifest.json
export_of_another_cell
    series-cell 1 data/manifest.json
    tree-base 1 data/manifest.json
content_left_out_later
    series-scope 1 data/manifest.json
filter_in_a_later_export_only
    series-scope 1 data/manifest.json
content_file_is_gone
    content-missing 0 prices_1
    ocfl-valid 0 data/ocfl/prices/v1/content/見積書.txt
wrong_inventory_digest
    ocfl-valid 0 data/ocfl/prices/v1/inventory.json.sha512
other_layout_file
    ocfl-layout 0 data/ocfl/ocfl_layout.json
object_in_the_wrong_place
    content-missing 0 prices_1
    ocfl-layout 0 data/ocfl/0000/0000/prices
    ocfl-layout 0 data/ocfl/prices/0=ocfl_object_1.1
    ocfl-layout 0 data/ocfl/prices/inventory.json
    ocfl-layout 0 data/ocfl/prices/inventory.json.sha512
version_directory_again
    ocfl-layout 1 data/ocfl/quote/v1/content/見積書.txt
    ocfl-layout 1 data/ocfl/quote/v1/inventory.json
    ocfl-layout 1 data/ocfl/quote/v1/inventory.json.sha512
inventory_with_fixity
    ocfl-inventory 0 data/ocfl/prices/inventory.json
    ocfl-inventory 0 data/ocfl/prices/v1/inventory.json
inventory_with_another_message
    content-missing 0 prices_1
    ocfl-versions 0 prices_1
inventory_with_two_messages_in_the_wrong_order
    content-corrupt 0 quote_1
    content-corrupt 0 quote_2
    ocfl-versions 0 quote_1
    ocfl-versions 0 quote_2
object_with_its_versions_in_the_wrong_order
    ocfl-inventory 0 data/ocfl/quote/inventory.json
    ocfl-state 0 quote_1
    ocfl-state 0 quote_2
    ocfl-versions 0 quote_1
    ocfl-versions 0 quote_2
two_versions_with_one_message
    content-missing 0 quote_2
    ocfl-versions 0 quote_2
content_file_with_another_name_than_the_filename
    ocfl-state 0 prices_1
content_file_with_a_filename_that_is_not_allowed
    ocfl-state 0 prices_1
inventory_with_an_escape
    ocfl-inventory 0 data/ocfl/prices/inventory.json
    ocfl-inventory 0 data/ocfl/prices/v1/inventory.json
last_version_without_its_inventory
    ocfl-inventory 0 data/ocfl/quote/v2/inventory.json
last_version_of_an_earlier_export_without_its_inventory
    ocfl-inventory 0 data/ocfl/quote/v1/inventory.json
empty_version_without_its_inventory
    ocfl-inventory 0 data/ocfl/quote/v1/inventory.json
    ocfl-valid 0 data/ocfl/quote/v1
two_versions_without_their_inventories
    ocfl-inventory 0 data/ocfl/quote/v1/inventory.json
    ocfl-inventory 1 data/ocfl/quote/v2/inventory.json
last_version_without_the_digest_of_its_inventory
    ocfl-inventory 0 data/ocfl/quote/v2/inventory.json.sha512
    ocfl-valid 0 data/ocfl/quote/v2/inventory.json.sha512
inventory_in_a_version_before_the_last
    ocfl-inventory 0 data/ocfl/quote/v1/inventory.json
digest_of_an_inventory_in_a_version_before_the_last
    ocfl-inventory 0 data/ocfl/quote/v1/inventory.json.sha512
    ocfl-valid 0 data/ocfl/quote/v1/inventory.json.sha512
inventory_in_a_version_before_the_last_of_an_earlier_export
    ocfl-inventory 0 data/ocfl/quote/v1/inventory.json
inventory_in_a_version_before_the_last_of_a_later_export
    ocfl-inventory 1 data/ocfl/quote/v2/inventory.json
object_is_gone
    content-missing 0 prices_1
    ocfl-layout 0 data/ocfl/prices/0=ocfl_object_1.1
    ocfl-layout 0 data/ocfl/prices/inventory.json
    ocfl-layout 0 data/ocfl/prices/inventory.json.sha512
    ocfl-versions 0 prices
destroyed_content_is_still_there
    ocfl-state 0 quote_1
destroyed_content_before_the_last_version_is_still_there
    ocfl-inventory 0 data/ocfl/quote/v1/inventory.json
    ocfl-state 0 quote_1
version_before_the_last_is_empty_with_no_tombstone
    content-missing 0 quote_1
    ocfl-inventory 0 data/ocfl/quote/v1/inventory.json
    ocfl-state 0 quote_1
last_version_without_its_record
    ocfl-layout 0 data/ocfl/quote/inventory.json
    ocfl-versions 0 data/ocfl/quote/inventory.json
wrong_inventories_before_a_version_without_its_record
    ocfl-inventory 0 data/ocfl/quote/v1/inventory.json
    ocfl-inventory 0 data/ocfl/quote/v4/inventory.json
    ocfl-layout 0 data/ocfl/quote/inventory.json
    ocfl-valid 0 data/ocfl/quote/v4
    ocfl-versions 0 data/ocfl/quote/inventory.json
version_without_its_record_before_another
    ocfl-layout 0 data/ocfl/quote/inventory.json
    ocfl-state 0 quote_3
    ocfl-versions 0 data/ocfl/quote/inventory.json
    ocfl-versions 0 quote_3
content_gone_before_its_tombstone
    content-missing 0 quote_1
    ocfl-valid 0 data/ocfl/quote/v1/content/見積書.txt
object_again_with_no_new_version
    ocfl-layout 1 data/ocfl/prices/0=ocfl_object_1.1
    ocfl-layout 1 data/ocfl/prices/inventory.json
    ocfl-layout 1 data/ocfl/prices/inventory.json.sha512
later_export_without_the_object_declaration
    ocfl-layout 1 data/ocfl/quote/0=ocfl_object_1.1
later_export_without_the_inventory_digest
    ocfl-layout 1 data/ocfl/quote/inventory.json.sha512
    ocfl-valid 1 data/ocfl/quote/inventory.json
later_export_without_the_inventory
    content-missing 1 quote_2
    ocfl-layout 1 data/ocfl/quote/inventory.json
    ocfl-valid 1 data/ocfl/quote/inventory.json.sha512
    ocfl-valid 1 data/ocfl/quote/v2
    ocfl-versions 1 quote_2
earlier_export_with_another_object_declaration
    ocfl-layout 0 data/ocfl/quote/0=ocfl_object_1.1
earlier_export_with_a_wrong_inventory_digest
    ocfl-layout 0 data/ocfl/quote/inventory.json.sha512
earlier_export_with_a_malformed_inventory_digest
    ocfl-layout 0 data/ocfl/quote/inventory.json.sha512
earlier_export_with_the_inventory_of_the_later_one
    ocfl-layout 0 data/ocfl/quote/inventory.json
earlier_export_with_an_inventory_before_its_last_version
    content-missing 0 quote_2
    ocfl-layout 0 data/ocfl/quote/inventory.json
earlier_export_with_an_inventory_in_other_bytes
    ocfl-inventory 0 data/ocfl/quote/inventory.json
earlier_export_with_an_empty_directory_of_a_later_version
    ocfl-layout 0 data/ocfl/quote/v2/content
later_export_with_an_empty_directory_of_an_earlier_version
    ocfl-layout 1 data/ocfl/quote/v1/content
later_inventory_that_renames_earlier_content
    ocfl-state 1 data/ocfl/quote/inventory.json
    ocfl-valid 1 data/ocfl/quote/v1/content/renamed
    ocfl-valid 1 data/ocfl/quote/v1/content/見積書.txt
    ocfl-valid 1 data/ocfl/quote/v1/inventory.json
later_inventory_with_another_name_in_an_earlier_state
    ocfl-inventory 1 data/ocfl/quote/inventory.json
    ocfl-inventory 1 data/ocfl/quote/v2/inventory.json
    ocfl-state 1 data/ocfl/quote/inventory.json
    ocfl-valid 1 data/ocfl/quote/v1/inventory.json
later_inventory_with_another_earlier_content_path
    ocfl-inventory 1 data/ocfl/quote/inventory.json
    ocfl-inventory 1 data/ocfl/quote/v2/inventory.json
    ocfl-valid 1 data/ocfl/quote/v1/content/other
later_inventory_without_the_earlier_content_path
    ocfl-inventory 1 data/ocfl/quote/inventory.json
    ocfl-inventory 1 data/ocfl/quote/v2/inventory.json
    ocfl-valid 1 data/ocfl/quote/v1/content/見積書.txt
    ocfl-valid 1 data/ocfl/quote/v1/inventory.json
second_of_three_inventories_with_another_time
    ocfl-inventory 1 data/ocfl/quote/inventory.json
later_export_with_an_empty_directory_in_earlier_content
    ocfl-layout 1 data/ocfl/quote/v1/content/empty
    ocfl-valid 1 data/ocfl/quote/v1/content/empty
two_inventories_with_different_wrong_times
    ocfl-inventory 0 data/ocfl/quote/inventory.json
    ocfl-inventory 0 data/ocfl/quote/v1/inventory.json
    ocfl-inventory 1 data/ocfl/quote/inventory.json
two_inventories_that_rename_content_differently
    content-missing 0 quote_1
    ocfl-inventory 0 data/ocfl/quote/inventory.json
    ocfl-inventory 0 data/ocfl/quote/v1/inventory.json
    ocfl-state 1 data/ocfl/quote/inventory.json
    ocfl-valid 0 data/ocfl/quote/v1/content/one
    ocfl-valid 0 data/ocfl/quote/v1/content/見積書.txt
    ocfl-valid 1 data/ocfl/quote/v1/content/two
    ocfl-valid 1 data/ocfl/quote/v1/content/見積書.txt
    ocfl-valid 1 data/ocfl/quote/v1/inventory.json
two_inventories_that_list_different_missing_files
    ocfl-inventory 0 data/ocfl/quote/inventory.json
    ocfl-inventory 0 data/ocfl/quote/v1/inventory.json
    ocfl-inventory 1 data/ocfl/quote/inventory.json
    ocfl-inventory 1 data/ocfl/quote/v2/inventory.json
    ocfl-valid 0 data/ocfl/quote/v1/content/one
    ocfl-valid 1 data/ocfl/quote/v1/content/two
    ocfl-valid 1 data/ocfl/quote/v1/inventory.json
last_of_three_inventories_is_the_first_one
    content-missing 2 quote_3
    ocfl-layout 2 data/ocfl/quote/inventory.json
    ocfl-valid 2 data/ocfl/quote/v2
    ocfl-valid 2 data/ocfl/quote/v3
    ocfl-versions 2 data/ocfl/quote/inventory.json
    ocfl-versions 2 quote_3
inventory_of_a_version_lists_an_earlier_file
    ocfl-inventory 1 data/ocfl/quote/inventory.json
    ocfl-inventory 1 data/ocfl/quote/v2/inventory.json
    ocfl-valid 1 data/ocfl/quote/v1/content/other
    ocfl-valid 1 data/ocfl/quote/v2/inventory.json
last_of_three_inventories_renames_content
    ocfl-state 2 data/ocfl/quote/inventory.json
    ocfl-valid 2 data/ocfl/quote/v1/content/renamed
    ocfl-valid 2 data/ocfl/quote/v1/content/見積書.txt
    ocfl-valid 2 data/ocfl/quote/v1/inventory.json
    ocfl-valid 2 data/ocfl/quote/v2/inventory.json
second_of_three_inventories_renames_content
    ocfl-state 1 data/ocfl/quote/inventory.json
    ocfl-valid 1 data/ocfl/quote/v1/content/renamed
    ocfl-valid 1 data/ocfl/quote/v1/content/見積書.txt
    ocfl-valid 1 data/ocfl/quote/v1/inventory.json
later_inventory_with_another_time_of_an_earlier_version
    ocfl-inventory 1 data/ocfl/quote/inventory.json
later_inventory_with_another_id
    ocfl-inventory 1 data/ocfl/quote/inventory.json
    ocfl-valid 1 data/ocfl/quote/v1/inventory.json
second_of_three_exports_without_its_version_directory
    ocfl-inventory 1 data/ocfl/quote/v2/inventory.json
    ocfl-valid 1 data/ocfl/quote/v2
later_export_with_an_object_above_an_earlier_one
    ocfl-layout 1 data/ocfl/dd36/3c00
    ocfl-layout 1 data/ocfl/dd36/3c00/0=ocfl_object_1.1
    ocfl-valid 1 data/ocfl/dd36/3c00/inventory.json
earlier_export_with_an_object_above_a_later_one
    ocfl-layout 0 data/ocfl/1c1b/5f86
    ocfl-layout 0 data/ocfl/1c1b/5f86/0=ocfl_object_1.1
    ocfl-valid 0 data/ocfl/1c1b/5f86/inventory.json
earlier_export_with_two_object_declarations
    ocfl-layout 0 data/ocfl/quote/0=ocfl_object_1.0
    ocfl-valid 0 data/ocfl/quote
object_with_a_log_called_content
    ocfl-layout 0 data/ocfl/quote/logs/content/x.bin
object_with_a_log_called_inventory
    ocfl-layout 0 data/ocfl/quote/logs/inventory.json
object_with_an_extension
    ocfl-layout 0 data/ocfl/quote/extensions/content/x.bin
earlier_export_with_another_root_declaration
    ocfl-layout 0 data/ocfl/0=ocfl_1.1
later_export_with_two_object_declarations
    ocfl-layout 1 data/ocfl/quote/0=ocfl_object_1.0
    ocfl-valid 1 data/ocfl/quote
content_gone_from_an_object_that_grew_later
    content-missing 0 quote_1
    ocfl-valid 0 data/ocfl/quote/v1/content/見積書.txt
inventory_with_another_time
    ocfl-inventory 0 data/ocfl/prices/inventory.json
inventory_with_a_time_written_in_another_way
    ocfl-inventory 0 data/ocfl/quote/inventory.json
earlier_inventory_with_another_message
    ocfl-inventory 0 data/ocfl/quote/v1/inventory.json
content_directory_for_destroyed_content
    ocfl-state 0 quote_1
record_differs_between_runs
    cell-checkpoint 0 data/manifest.json
    cell-checkpoint 1 data/manifest.json
    cell-record 1 quote
    cell-tree 1 quote
filtered_run_has_another_hash_for_a_record
    cell-checkpoint 0 data/manifest.json
    cell-checkpoint 1 data/manifest.json
    cell-tree 1 data/tree.jsonl:1
filtered_run_has_another_hash_for_two_records
    cell-checkpoint 0 data/manifest.json
    cell-checkpoint 1 data/manifest.json
    cell-tree 1 data/tree.jsonl:1
filtered_run_given_first_has_another_hash
    cell-tree 0 data/tree.jsonl:1
record_before_the_last_is_gone_from_a_later_run
    cell-checkpoint 0 data/manifest.json
    cell-record 1 sent
    cell-tree 1 sent
tree_forks
    cell-checkpoint 0 data/manifest.json
    cell-checkpoint 1 data/manifest.json
    cell-tree 1 other
filter_hides_a_relabel
    cell-filter-kept 1 data/tree.jsonl:1
filter_hides_a_tombstone
    cell-filter-kept 1 data/tree.jsonl:1
filter_hides_a_tombstone_in_an_export_with_content
    cell-filter-kept 1 data/tree.jsonl:1
    content-missing 1 quote_1
    ocfl-state 1 quote_1
filter_hides_an_embedded_event
    cell-filter-kept 1 data/tree.jsonl:1
filter_hides_an_embedded_event_in_an_export_with_content
    cell-filter-kept 1 data/tree.jsonl:1
    ocfl-layout 1 data/ocfl/quote/inventory.json
    ocfl-versions 1 data/ocfl/quote/inventory.json
embedded_event_before_its_target
    reference-order 0 embedded
embedded_event_after_a_tombstone
    embed-target 0 embedded
    tombstone-target 0 tombstone
embedded_event_in_a_later_export_than_a_tombstone
    embed-target 1 embedded
    tombstone-target 0 tombstone
embedded_event_for_a_version_that_was_embedded
    embed-target 0 embedded
two_embedded_events_for_one_version
    embed-target 0 again
    id-name 0 again
embedded_event_with_version_7
    id-name 0 embedded
    id-version 0 embedded
embedded_event_with_another_digest
    version-pointer 1 embedded
embedded_event_names_nothing
    reference-found 0 embedded
embedded_event_for_a_document
    reference-type 0 embedded
filter_leaves_out_the_target_of_an_embedded_event
    filter-parent 0 embedded
content_embedded_later_is_gone
    content-missing 1 draft
    ocfl-valid 1 data/ocfl/quote/v3/content/見積書.txt
inventory_with_the_time_of_a_version_embedded_later
    ocfl-inventory 1 data/ocfl/quote/inventory.json
later_inventory_with_the_time_of_a_version_embedded_later
    ocfl-inventory 1 data/ocfl/quote/inventory.json
later_inventory_with_the_id_of_an_embedded_event
    ocfl-versions 1 data/ocfl/quote/inventory.json
inventory_with_the_id_of_an_embedded_event
    content-missing 0 draft
    ocfl-versions 0 embedded
inventory_with_another_message_and_a_run_without_the_version
    content-missing 0 draft
    ocfl-versions 0 embedded
later_event_with_the_id_of_an_earlier_one
    record-id-unique 1 event
"""


def _read(text: str) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    name = ""
    for line in text.strip().splitlines():
        if line.startswith(" "):
            found[name].append(line.strip())
        else:
            name = line
            found[name] = []
    return found


PLACES = _read(_TEXT)
