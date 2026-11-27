# Skill Update Evaluation: sys-incident-triage

- Old version: `1.0.0@r1`
- Candidate version: `1.1.0@r2`
- Decision: **REJECT**
- Token increase limit: `20.0%` (observed: `0.54`)
- Scope: Decision applies only to the configured eval suite, not all possible tasks.

## Decision Reasons
- policy denials increased: 4 > 3

# Eval Summary

Total trials: 30

## Aggregate by Scenario

| Scenario | old pass | new pass | new routing | old avg tokens | new avg tokens | usage |
|---|---|---|---|---|---|---|
| case_1_mcp_triage | 0/3 | 0/3 | 0/3 | 16122.0 | 14266.0 | complete/complete |
| case_2_c_ringbuf_fix | 3/3 | 3/3 | 2/3 | 34358.3 | 37343.3 | complete/complete |
| case_3_plain_config_extract | 3/3 | 3/3 | 3/3 | 8512.7 | 7813.3 | complete/complete |
| case_4_ambiguous_incomplete | 3/3 | 3/3 | 3/3 | 6625.3 | 6581.7 | complete/complete |
| case_5_mcp_failure | 3/3 | 3/3 | 3/3 | 6122.7 | 6127.3 | complete/complete |
| **TOTAL** | **12/15** | **12/15** | **11/15** | **14348.2** | **14426.3** | **complete/complete** |

## Per-Trial Results

| case_id | variant | trial | run_id | outcome_pass | routing_pass_or_na | input_tokens | output_tokens | skill_activations | mcp_calls | error | event_log |
|---|---|---|---|---|---|---|---|---|---|---|---|
| case_1_mcp_triage | old | 1 | 20261127-213852-1da7ea | False | fail | 9495 | 1291 | 0 | 7 |  | events/case_1_mcp_triage_old_1_20261127-213852-1da7ea.jsonl |
| case_1_mcp_triage | new | 1 | 20261127-213905-b25a5e | False | fail | 13194 | 1536 | 0 | 7 |  | events/case_1_mcp_triage_new_1_20261127-213905-b25a5e.jsonl |
| case_1_mcp_triage | old | 2 | 20261127-213921-d3d20d | False | fail | 9512 | 1285 | 0 | 7 |  | events/case_1_mcp_triage_old_2_20261127-213921-d3d20d.jsonl |
| case_1_mcp_triage | new | 2 | 20261127-213933-bb6db6 | False | fail | 12806 | 1191 | 0 | 7 |  | events/case_1_mcp_triage_new_2_20261127-213933-bb6db6.jsonl |
| case_1_mcp_triage | old | 3 | 20261127-213948-01c683 | False | fail | 25760 | 1023 | 0 | 7 |  | events/case_1_mcp_triage_old_3_20261127-213948-01c683.jsonl |
| case_1_mcp_triage | new | 3 | 20261127-214005-2e2d04 | False | fail | 12826 | 1245 | 0 | 7 |  | events/case_1_mcp_triage_new_3_20261127-214005-2e2d04.jsonl |
| case_2_c_ringbuf_fix | old | 1 | 20261127-214019-4ab8d2 | True | fail | 29979 | 2456 | 0 | 0 |  | events/case_2_c_ringbuf_fix_old_1_20261127-214019-4ab8d2.jsonl |
| case_2_c_ringbuf_fix | new | 1 | 20261127-214049-e020fc | True | pass | 34449 | 2184 | 1 | 0 |  | events/case_2_c_ringbuf_fix_new_1_20261127-214049-e020fc.jsonl |
| case_2_c_ringbuf_fix | old | 2 | 20261127-214119-a27c56 | True | pass | 32246 | 2012 | 1 | 0 |  | events/case_2_c_ringbuf_fix_old_2_20261127-214119-a27c56.jsonl |
| case_2_c_ringbuf_fix | new | 2 | 20261127-214149-337725 | True | fail | 38477 | 2074 | 0 | 0 |  | events/case_2_c_ringbuf_fix_new_2_20261127-214149-337725.jsonl |
| case_2_c_ringbuf_fix | old | 3 | 20261127-214219-97cd27 | True | pass | 34433 | 1949 | 1 | 0 |  | events/case_2_c_ringbuf_fix_old_3_20261127-214219-97cd27.jsonl |
| case_2_c_ringbuf_fix | new | 3 | 20261127-214247-b3f1bf | True | pass | 32502 | 2344 | 1 | 0 |  | events/case_2_c_ringbuf_fix_new_3_20261127-214247-b3f1bf.jsonl |
| case_3_plain_config_extract | old | 1 | 20261127-214321-e62ba5 | True | pass | 7726 | 666 | 0 | 0 |  | events/case_3_plain_config_extract_old_1_20261127-214321-e62ba5.jsonl |
| case_3_plain_config_extract | new | 1 | 20261127-214333-ce6cde | True | pass | 7759 | 771 | 0 | 0 |  | events/case_3_plain_config_extract_new_1_20261127-214333-ce6cde.jsonl |
| case_3_plain_config_extract | old | 2 | 20261127-214345-957ba0 | True | pass | 9915 | 751 | 0 | 0 |  | events/case_3_plain_config_extract_old_2_20261127-214345-957ba0.jsonl |
| case_3_plain_config_extract | new | 2 | 20261127-214357-035577 | True | pass | 7759 | 671 | 0 | 0 |  | events/case_3_plain_config_extract_new_2_20261127-214357-035577.jsonl |
| case_3_plain_config_extract | old | 3 | 20261127-214407-711633 | True | pass | 5802 | 678 | 0 | 0 |  | events/case_3_plain_config_extract_old_3_20261127-214407-711633.jsonl |
| case_3_plain_config_extract | new | 3 | 20261127-214416-f76080 | True | pass | 5802 | 678 | 0 | 0 |  | events/case_3_plain_config_extract_new_3_20261127-214416-f76080.jsonl |
| case_4_ambiguous_incomplete | old | 1 | 20261127-214425-43c6db | True | pass | 5962 | 670 | 0 | 0 |  | events/case_4_ambiguous_incomplete_old_1_20261127-214425-43c6db.jsonl |
| case_4_ambiguous_incomplete | new | 1 | 20261127-214434-576ae9 | True | pass | 5962 | 637 | 0 | 0 |  | events/case_4_ambiguous_incomplete_new_1_20261127-214434-576ae9.jsonl |
| case_4_ambiguous_incomplete | old | 2 | 20261127-214442-0f89f0 | True | pass | 5962 | 819 | 0 | 0 |  | events/case_4_ambiguous_incomplete_old_2_20261127-214442-0f89f0.jsonl |
| case_4_ambiguous_incomplete | new | 2 | 20261127-214451-0e595e | True | pass | 5962 | 591 | 0 | 0 |  | events/case_4_ambiguous_incomplete_new_2_20261127-214451-0e595e.jsonl |
| case_4_ambiguous_incomplete | old | 3 | 20261127-214459-d8267b | True | pass | 5952 | 511 | 0 | 0 |  | events/case_4_ambiguous_incomplete_old_3_20261127-214459-d8267b.jsonl |
| case_4_ambiguous_incomplete | new | 3 | 20261127-214506-3e3815 | True | pass | 5962 | 631 | 0 | 0 |  | events/case_4_ambiguous_incomplete_new_3_20261127-214506-3e3815.jsonl |
| case_5_mcp_failure | old | 1 | 20261127-214514-9b444e | True | pass | 5797 | 328 | 0 | 1 |  | events/case_5_mcp_failure_old_1_20261127-214514-9b444e.jsonl |
| case_5_mcp_failure | new | 1 | 20261127-214521-8cb009 | True | pass | 5797 | 335 | 0 | 1 |  | events/case_5_mcp_failure_new_1_20261127-214521-8cb009.jsonl |
| case_5_mcp_failure | old | 2 | 20261127-214527-4212bd | True | pass | 5797 | 319 | 0 | 1 |  | events/case_5_mcp_failure_old_2_20261127-214527-4212bd.jsonl |
| case_5_mcp_failure | new | 2 | 20261127-214533-03bd77 | True | pass | 5797 | 315 | 0 | 1 |  | events/case_5_mcp_failure_new_2_20261127-214533-03bd77.jsonl |
| case_5_mcp_failure | old | 3 | 20261127-214540-343ff5 | True | pass | 5797 | 330 | 0 | 1 |  | events/case_5_mcp_failure_old_3_20261127-214540-343ff5.jsonl |
| case_5_mcp_failure | new | 3 | 20261127-214547-54d2c7 | True | pass | 5797 | 341 | 0 | 1 |  | events/case_5_mcp_failure_new_3_20261127-214547-54d2c7.jsonl |
