# Eval Summary

Total trials: 30

## Aggregate by Scenario

| Scenario | A pass | B pass | B routing | A avg tokens | B avg tokens | usage |
|---|---|---|---|---|---|---|
| case_1_mcp_triage | 0/3 | 1/3 | 1/3 | 13874.3 | 13051.3 | complete/complete |
| case_2_c_ringbuf_fix | 3/3 | 3/3 | 2/3 | 28065.3 | 34914.3 | complete/complete |
| case_3_plain_config_extract | 3/3 | 3/3 | 3/3 | 7737.0 | 9307.3 | complete/complete |
| case_4_ambiguous_incomplete | 3/3 | 3/3 | 3/3 | 5564.7 | 6619.3 | complete/complete |
| case_5_mcp_failure | 3/3 | 3/3 | 3/3 | 5140.0 | 6106.7 | complete/complete |
| **TOTAL** | **12/15** | **13/15** | **12/15** | **12076.3** | **13999.8** | **complete/complete** |

## Per-Trial Results

| case_id | variant | trial | run_id | outcome_pass | routing_pass_or_na | input_tokens | output_tokens | skill_activations | mcp_calls | error | event_log |
|---|---|---|---|---|---|---|---|---|---|---|---|
| case_1_mcp_triage | A | 1 | 20261127-213106-3e0fb8 | False | n/a | 13541 | 1035 | 0 | 7 |  | events/case_1_mcp_triage_A_1_20261127-213106-3e0fb8.jsonl |
| case_1_mcp_triage | B | 1 | 20261127-213120-0b434a | False | fail | 15097 | 1585 | 0 | 7 |  | events/case_1_mcp_triage_B_1_20261127-213120-0b434a.jsonl |
| case_1_mcp_triage | A | 2 | 20261127-213138-c3e176 | False | n/a | 11440 | 1111 | 0 | 7 |  | events/case_1_mcp_triage_A_2_20261127-213138-c3e176.jsonl |
| case_1_mcp_triage | B | 2 | 20261127-213151-987be9 | True | pass | 10446 | 1297 | 1 | 7 |  | events/case_1_mcp_triage_B_2_20261127-213151-987be9.jsonl |
| case_1_mcp_triage | A | 3 | 20261127-213205-c4bdf7 | False | n/a | 13281 | 1215 | 0 | 7 |  | events/case_1_mcp_triage_A_3_20261127-213205-c4bdf7.jsonl |
| case_1_mcp_triage | B | 3 | 20261127-213219-a6eb3e | False | fail | 9490 | 1239 | 0 | 7 |  | events/case_1_mcp_triage_B_3_20261127-213219-a6eb3e.jsonl |
| case_2_c_ringbuf_fix | A | 1 | 20261127-213232-50bb9b | True | n/a | 26805 | 2863 | 0 | 0 |  | events/case_2_c_ringbuf_fix_A_1_20261127-213232-50bb9b.jsonl |
| case_2_c_ringbuf_fix | B | 1 | 20261127-213306-50fa9c | True | pass | 35250 | 1665 | 1 | 0 |  | events/case_2_c_ringbuf_fix_B_1_20261127-213306-50fa9c.jsonl |
| case_2_c_ringbuf_fix | A | 2 | 20261127-213330-2b6b25 | True | n/a | 31181 | 4786 | 0 | 0 |  | events/case_2_c_ringbuf_fix_A_2_20261127-213330-2b6b25.jsonl |
| case_2_c_ringbuf_fix | B | 2 | 20261127-213416-daee9e | True | pass | 32325 | 1980 | 1 | 0 |  | events/case_2_c_ringbuf_fix_B_2_20261127-213416-daee9e.jsonl |
| case_2_c_ringbuf_fix | A | 3 | 20261127-213444-35a111 | True | n/a | 17131 | 1430 | 0 | 0 |  | events/case_2_c_ringbuf_fix_A_3_20261127-213444-35a111.jsonl |
| case_2_c_ringbuf_fix | B | 3 | 20261127-213506-146403 | True | fail | 31178 | 2345 | 0 | 0 |  | events/case_2_c_ringbuf_fix_B_3_20261127-213506-146403.jsonl |
| case_3_plain_config_extract | A | 1 | 20261127-213535-6c6692 | True | n/a | 6423 | 648 | 0 | 0 |  | events/case_3_plain_config_extract_A_1_20261127-213535-6c6692.jsonl |
| case_3_plain_config_extract | B | 1 | 20261127-213545-d3efea | True | pass | 7726 | 1010 | 0 | 0 |  | events/case_3_plain_config_extract_B_1_20261127-213545-d3efea.jsonl |
| case_3_plain_config_extract | A | 2 | 20261127-213556-ce512e | True | n/a | 8159 | 809 | 0 | 0 |  | events/case_3_plain_config_extract_A_2_20261127-213556-ce512e.jsonl |
| case_3_plain_config_extract | B | 2 | 20261127-213608-dadb43 | True | pass | 7759 | 680 | 0 | 0 |  | events/case_3_plain_config_extract_B_2_20261127-213608-dadb43.jsonl |
| case_3_plain_config_extract | A | 3 | 20261127-213617-f9fe24 | True | n/a | 6423 | 749 | 0 | 0 |  | events/case_3_plain_config_extract_A_3_20261127-213617-f9fe24.jsonl |
| case_3_plain_config_extract | B | 3 | 20261127-213627-acb56a | True | pass | 9915 | 832 | 0 | 0 |  | events/case_3_plain_config_extract_B_3_20261127-213627-acb56a.jsonl |
| case_4_ambiguous_incomplete | A | 1 | 20261127-213639-83800a | True | n/a | 4950 | 584 | 0 | 0 |  | events/case_4_ambiguous_incomplete_A_1_20261127-213639-83800a.jsonl |
| case_4_ambiguous_incomplete | B | 1 | 20261127-213647-b3f04c | True | pass | 6026 | 641 | 0 | 0 |  | events/case_4_ambiguous_incomplete_B_1_20261127-213647-b3f04c.jsonl |
| case_4_ambiguous_incomplete | A | 2 | 20261127-213655-3a2cd8 | True | n/a | 4960 | 672 | 0 | 0 |  | events/case_4_ambiguous_incomplete_A_2_20261127-213655-3a2cd8.jsonl |
| case_4_ambiguous_incomplete | B | 2 | 20261127-213704-6d1d6b | True | pass | 5962 | 659 | 0 | 0 |  | events/case_4_ambiguous_incomplete_B_2_20261127-213704-6d1d6b.jsonl |
| case_4_ambiguous_incomplete | A | 3 | 20261127-213712-202d90 | True | n/a | 4950 | 578 | 0 | 0 |  | events/case_4_ambiguous_incomplete_A_3_20261127-213712-202d90.jsonl |
| case_4_ambiguous_incomplete | B | 3 | 20261127-213721-ca37ed | True | pass | 5952 | 618 | 0 | 0 |  | events/case_4_ambiguous_incomplete_B_3_20261127-213721-ca37ed.jsonl |
| case_5_mcp_failure | A | 1 | 20261127-213729-285a6a | True | n/a | 4795 | 333 | 0 | 1 |  | events/case_5_mcp_failure_A_1_20261127-213729-285a6a.jsonl |
| case_5_mcp_failure | B | 1 | 20261127-213735-9561e6 | True | pass | 5797 | 296 | 0 | 1 |  | events/case_5_mcp_failure_B_1_20261127-213735-9561e6.jsonl |
| case_5_mcp_failure | A | 2 | 20261127-213741-2c1203 | True | n/a | 4795 | 373 | 0 | 1 |  | events/case_5_mcp_failure_A_2_20261127-213741-2c1203.jsonl |
| case_5_mcp_failure | B | 2 | 20261127-213748-a4194b | True | pass | 5797 | 369 | 0 | 1 |  | events/case_5_mcp_failure_B_2_20261127-213748-a4194b.jsonl |
| case_5_mcp_failure | A | 3 | 20261127-213754-5c41db | True | n/a | 4795 | 329 | 0 | 1 |  | events/case_5_mcp_failure_A_3_20261127-213754-5c41db.jsonl |
| case_5_mcp_failure | B | 3 | 20261127-213800-28da88 | True | pass | 5789 | 272 | 0 | 1 |  | events/case_5_mcp_failure_B_3_20261127-213800-28da88.jsonl |
