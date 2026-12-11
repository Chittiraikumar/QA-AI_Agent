# Definition of a valid test case (Validator rules)

Four layers. Layers 1 and 2 run as code (no LLM, fast, deterministic). Layers 3 and 4 use the LLM with this rubric, and must cite the rule code.

## Layer 1: Structure (code)
| Code | Rule |
|---|---|
| ST-01 | Required fields present: ID, scenario, requirement, type, priority, status, evidence, verification path |
| ST-02 | ID unique and matches `TC-\d{3,}` |
| ST-03 | At least 1 step; steps numbered without gaps |
| ST-04 | Each step has an action; final expected result is non-empty |
| ST-05 | Status is CONFIRMED, ASSUMED or BLOCKED |
| ST-06 | Scenario, requirement and use-case IDs exist |
| ST-07 | Evidence tag present and every cited source exists in the digest |
| ST-08 | ASSUMED case lists at least one assumption and a linked question |

## Layer 2: Hygiene (code)
| Code | Rule |
|---|---|
| HY-01 | No vague phrases in expected results ("works properly", "as expected", "correctly", "successfully" alone) |
| HY-02 | No credentials or secrets (masking check) |
| HY-03 | No duplicate cases (same steps + data) |
| HY-04 | Referenced reusable flows exist (FLOW-...) and are not STALE |

## Layer 3: Quality (LLM rubric)
| Code | Rule |
|---|---|
| QL-01 | One objective per case (atomic) |
| QL-02 | Expected result is observable and measurable (value, message, state, count) |
| QL-03 | Test data is explicit and sufficient; nothing left for the tester to guess |
| QL-04 | Preconditions are complete and reproducible |
| QL-05 | Steps are in an order a person can follow without extra knowledge |
| QL-06 | Case does not depend on another case's result |
| QL-07 | Case actually tests the cited requirement (not a neighbouring one) |

## Layer 4: Verifiability and coverage
| Code | Rule |
|---|---|
| VF-01 | At least one verification path is named: API contract, UI observable, DB/state, log/event, documented rule, named human approver |
| VF-02 | If the feature is not built, the path still works against a contract, mock, document, or approver |
| VF-03 | Every requirement has at least one positive case; negative case where input or permission matters |
| VF-04 | Every use-case flow (main, alternate, exception) has a scenario |
| VF-05 | Boundary values covered where limits exist in the sources |

## Result
- PASS: no failures in layers 1 and 2, and no QL/VF failure of severity High.
- FAIL: returned to the Designer with the rule code and a fix instruction (max 3 rounds).
- BLOCKED: VF-01 cannot be met. A clarification question is raised and the cycle holds.
