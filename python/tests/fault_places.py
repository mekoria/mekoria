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
    bag-valid 0 data/chain.jsonl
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
record_later_than_its_export
    record-time 1 decision
record_twice_in_a_file
    record-count 1 data/records/decision.jsonl
    record-id-unique 1 decision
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
pointer_to_another_object
    version-pointer 0 quote_1
first_version_is_v2
    version-numbers 0 quote_1
two_versions_are_v1
    version-numbers 0 quote_2
version_times_go_back
    version-numbers 0 quote_1
edge_to_itself
    edge-ends 0 edge
record_with_a_cell_id_of_version_5
    id-version 1 decision
    record-cell 1 decision
person_named_by_the_second_identifier
    id-name 0 person
path_of_256_bytes
    version-pointer 0 version
actor_that_does_not_exist
    reference-found 0 event
event_names_a_later_version
    reference-found 0 event
event_in_a_later_export_names_nothing
    reference-found 1 event
actor_is_a_document
    reference-type 0 event
event_approves_a_person
    reference-type 0 event
filter_leaves_out_a_document
    filter-parent 0 prices_1
document_in_a_later_export_than_its_version
    filter-parent 0 prices_1
chain_line_with_two_members
    chain-schema 0 data/chain.jsonl:1
full_export_with_a_base
    chain-base 0 data/manifest.json
    chain-link 0 event
    manifest-schema 0 data/manifest.json
base_is_not_the_head_before
    chain-base 1 data/manifest.json
    chain-link 1 sent
chained_record_changed
    chain-match 0 data/chain.jsonl:2
    chain-match 0 sent
prev_hash_changed
    chain-link 0 sent
head_is_another
    chain-head 0 data/manifest.json
chain_length_is_wrong
    chain-count 0 data/manifest.json
omitted_line_with_no_filter
    chain-omitted 0 data/chain.jsonl:2
    manifest-schema 0 data/manifest.json
chain_times_go_back
    chain-time 0 event
two_chain_times_before_a_later_one
    chain-time 0 early
    chain-time 0 middle
chain_line_with_no_record
    chain-count 0 data/manifest.json
    chain-match 0 data/chain.jsonl:2
label_set_and_unset
    relabel-names 0 event
relabel_gives_a_person_a_hold
    relabel-target 0 event
relabel_targets_a_later_record
    relabel-target 0 event
tombstone_occurred_after_it_was_recorded
    tombstone-time 0 tombstone
content_destroyed_under_a_hold
    tombstone-hold 0 tombstone
content_destroyed_under_a_hold_and_another_label
    tombstone-hold 0 tombstone
tombstone_names_another_policy
    tombstone-policy 0 tombstone
tombstone_for_a_version_with_no_policy
    tombstone-policy 0 tombstone
content_destroyed_too_early
    tombstone-early 0 tombstone
two_exports_with_one_id
    series-links 1 data/manifest.json
export_of_another_cell
    chain-base 1 data/manifest.json
    series-cell 1 data/manifest.json
content_left_out_later
    series-scope 1 data/manifest.json
record_not_later_than_the_export_before
    series-time 1 decision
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
    ocfl-inventory 0 data/ocfl/prices/inventory.json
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
wrong_inventories_before_versions_without_their_records
    ocfl-inventory 0 data/ocfl/quote/v1/inventory.json
    ocfl-inventory 0 data/ocfl/quote/v4/inventory.json
    ocfl-layout 0 data/ocfl/quote/inventory.json
    ocfl-valid 0 data/ocfl/quote/v4
    ocfl-versions 0 data/ocfl/quote/inventory.json
    version-numbers 0 version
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
earlier_inventory_with_another_message
    ocfl-inventory 0 data/ocfl/quote/v1/inventory.json
content_directory_for_destroyed_content
    ocfl-state 0 quote_1
record_differs_between_runs
    cell-record 1 quote
record_is_gone_from_a_later_run
    cell-record-kept 0 decision
chain_forks
    cell-chain 1 data/chain.jsonl:2
    cell-chain-kept 0 data/manifest.json
    cell-chain-kept 0 event
    cell-chain-kept 1 data/manifest.json
    cell-chain-kept 1 other
    cell-record-kept 0 event
    cell-record-kept 1 other
last_event_is_gone_from_a_later_run
    cell-chain-kept 0 data/manifest.json
    cell-chain-kept 0 sent
    cell-record-kept 0 decision
    cell-record-kept 0 edge
    cell-record-kept 0 quote_2
    cell-record-kept 0 sent
run_lacks_the_head_of_an_export_at_the_same_time
    cell-chain-kept 0 data/manifest.json
filter_hides_a_relabel
    cell-filter-kept 1 data/chain.jsonl:2
filter_hides_a_relabel_of_a_run_with_a_broken_chain
    cell-filter-kept 1 data/chain.jsonl:2
    chain-head 0 data/manifest.json
record_that_only_a_run_that_is_not_whole_has
    cell-record-kept 0 decision
later_event_with_the_id_of_an_earlier_one
    record-id-unique 1 event
content_destroyed_before_an_export_that_lacks_the_tombstone
    cell-destroyed 1 tombstone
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
