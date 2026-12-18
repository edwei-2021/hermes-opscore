# L2∕L3 hermes-opscore — External Review Request (round 4: closure of review 0527262)

> 摘要（中文）：本文件是 L2 排程∕L3 政策投遞層的送審說明，給外部覆核專家使用。
> 上一輪覆核 pin `05272623`、判「契約與實作不一致、9 支證物測全紅」。本輪修複全部
> 10 項發現（4 Blocker∕4 High∕2 Medium），證物測**未改一字**原封收錄進 repo 同場跑 CI，
> 現 pin 在 `109e57b0dbe8dec9c80d8cfca5e9896c82a4b6a0`，62 測全綠、CI 四腿
> （ubuntu∕windows × 3.11∕3.13）全綠含乾淨環境 wheel 煙測。請逐項裁定收案或開新證物。

**Pinned revision to review:**
`edwei-2021/hermes-opscore@109e57b0dbe8dec9c80d8cfca5e9896c82a4b6a0` (branch `main`)
**Previous review pinned:** `05272623ce0ac2ac35c6f75bd65926d41ac5210a` (verdict: “contract
and implementation not yet consistent”; 9 acceptance probes red)
**SPEC:** `docs/SPEC.md` (v2, Traditional Chinese; the clauses added while closing this
review are labelled 「覆核 0527262-B1∕H1∕H4∕H5」 inline). Code∕test identifiers are English.

## 1. Scope and deliberate boundaries (unchanged, user-approved)

- **Restart boundary:** a replacement process must start clean and accept *new* work.
  Old runs, slots, and in-flight deliveries are intentionally discarded. There is
  **no** outbox, no delivery replay, no old-slot recovery, no cross-restart crash
  ledger — by contract (SPEC §0), and the previous review explicitly stated it does not
  require them. Requests to add persistence mechanisms beyond the task registry are out
  of scope.
- **Single-process core.** Cross-process outbound rate limiting is L0
  `hermes-egressd`'s job (closed∕released, `interface_version l0.2`, breaker fields
  `open`∕`give_up` boolean). Opscore reads L0 only through an injected
  `state_reader` callable; it never imports L0.
- **No production service entry point.** Opscore is a framework library; supervisor and
  L6 cron wiring are later layers. (Same evidence limit as the previous review.)

## 2. Finding-by-finding disposition

All fixes were made by changing existing modules — no new subsystems, no new
persistence. The reviewer's 9 probes are in the repo **byte-for-byte unmodified**:
`tests/test_contract_gaps.py`, sha256
`9826061a6a043ff6215cd9068259b34026dd1500fc03adc162c9538de27a1b2a`
— 9∕9 green, run in the same CI job as the own suite.

| # | Prior finding (priority) | Change at pinned revision | Green evidence (in `pytest tests -q`) |
| --- | --- | --- | --- |
| B1 | No enforced startup∕admission path | One admission API: `Scheduler(registry=…, state_reader=…, required_buckets=…)`. `startup()` runs the ordered sequence (config∕registry validation → empty runtime → future-cron reconciliation → L0 read → accept). **Every** `run_begin` rechecks paused state and required L0 buckets before granting a slot; blocked ⇒ `Yielded(reason)` with reason codes `paused`, `breaker_open:<bucket>`, `l0_state_unavailable:<bucket>`, `slot_timeout`. Pause blocks **scheduled** runs only; manual∕interactive pass — stated explicitly in SPEC §2 (受理閘). Raw `Scheduler` without injected deps is documented as test∕internal-only. | `test_startup_reconciles_future_cron_then_reads_l0`, `test_admission_paused_blocks_scheduled_only`, `test_admission_l0_blocks_every_priority`, `test_pause_state_survives_restart_and_reconciles_future_cron`, `test_old_process_killed_new_process_accepts_new_work` (**real OS process killed; fresh process starts empty-slot and accepts new work**), `test_replacement_process_starts_with_empty_slots` |
| B2 | Malformed L0 data not fail-closed | `breaker` must be a mapping with boolean `open`∕`give_up`; missing∕mistyped∕unreadable ⇒ `l0_state_unavailable:<bucket>` and no new run. Only explicit `open=False ∧ give_up=False` permits. | `test_malformed_l0_breaker_fails_closed`, `test_l0_read_failure_never_means_closed`, `test_l0_give_up_blocks_until_manual`, `test_l0_multi_bucket_and_reread_after_expiry` |
| B3 | Persisted desired state could diverge from live | Registry: full validation at load (top-level map, entries, booleans, cron, priority, buckets, cost class — malformed rejected); `get()` returns deep copies; mutations are transactional — serialize + `os.replace` **before** swapping live authority, failed write rolls memory back. | `test_registry_load_validates_desired_state`, `test_task_registry_get_cannot_mutate_desired_state`, `test_failed_registry_write_does_not_change_live_authority` |
| B4 | Policy-denial audit best-effort | Per-target **decision** audit records (including `policy_denied`) are written *before any transport call*; if any decision write fails ⇒ all reservations returned, `OpscoreError("audit_write_failed")`, **zero transport for the whole batch** (SPEC §0-10 batch guarantee). `receipt.audit_error` is reserved for **result**-audit failure after the attempt. | `test_policy_denial_audit_is_required`, `test_decision_audit_failure_blocks_all_sends`, `test_result_audit_failure_flags_receipt` |
| H1 | Safe retry suppressed after definite no-send | Reservation lifecycle defined (SPEC 「預扣生命週期」): `check_and_reserve` returns a token under one lock; `SENT` and conservative `UNKNOWN` keep the dedup∕cooldown window; **definite** no-send (`TransportDown`, missing transport) ⇒ `release(token)` — immediate manual retry succeeds; `release` frees only its own token. Failed attempts **do consume** rate capacity (documented separately). | `test_definite_transport_down_allows_immediate_safe_retry`, `test_token_release_only_frees_own_reservation`, `test_timeout_is_unknown_never_resent`, `test_last_credit_exactly_one_under_concurrency`, `test_transport_down_failed_single_attempt` |
| H2 | Published wheel lacked the error map | `error_map.json` moved **into the package** (`opscore/error_map.json`), declared as package data, loaded via `importlib.resources`. CI now: build wheel → fresh venv → `pip install dist/*.whl` → `tools/wheel_smoke.py` exercises every global class mapping from the installed wheel. | `test_error_map_shipped_in_package`, `test_error_map_is_single_source`, CI wheel-smoke step |
| H3 | Runtime acceptance differed from shipped schemas | One canonical validation path: real booleans required (`mute:"false"` rejected), `rate_capacity` strict int ≥ 1 (`1.9`∕bool rejected), finite real windows∕cooldowns, unknown fields rejected, message validation enforced for `Message(...)` construction **and** `from_dict` **and** `deliver`. Schema `routing.schema.json` aligned (no `minProperties` conflict, see M1). | `test_runtime_routing_rejects_string_mute_and_fractional_capacity`, `test_message_constructor_and_decoder_enforce_schema`, `test_message_validation`, `test_bad_fixture_also_rejected_by_runtime_gate` |
| H4 | Watchdog timeout∕output cap incomplete | Callable checks run in a supervised daemon thread with `join(timeout)` (cooperative contract documented); argv checks run via `Popen(shell=False)` with **streamed** stdout∕stderr, each hard-capped at 64,000 bytes (memory bounded), timeout ⇒ `kill()` + reap. | `test_watchdog_callable_has_timeout` (blocking callable), `test_watchdog_output_cap_bounds_reads` (subprocess overspilling the cap), `test_watchdog_pattern_timeout_and_callable` |
| M1 | Empty muted route unrepresentable | `{platforms: {}, mute: true}` is accepted by **both** runtime and schema; non-muted channels require ≥1 platform (runtime-enforced, stated in SPEC). | `test_mute_is_only_legal_empty_route` (both directions) |
| M2 | README described superseded journal∕recovery design | README rewritten to v2 restart boundary∕admission semantics with SPEC link. | manual∕doc review |

## 3. Independent verification

```bash
git clone https://github.com/edwei-2021/hermes-opscore.git
cd hermes-opscore
git checkout --detach 109e57b0dbe8dec9c80d8cfca5e9896c82a4b6a0
python3 -m venv .venv && .venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m pytest tests -q     # expected: 62 passed
#   (53 own contract tests + the 9 original acceptance probes, unmodified, in tests/test_contract_gaps.py)
.venv/bin/python -m pytest tests/test_contract_gaps.py -q   # expected: 9 passed
```

CI at this revision: GitHub Actions run **`50308126119`** — all four legs success
(`ubuntu-latest`∕`windows-latest` × Python 3.11∕3.13), each leg = full pytest suite
**plus** wheel build + clean-venv install + mapping smoke.

## 4. Honest limits at this revision

- Admission answers with `Yielded(reason)` (not an exception) — the prior review allowed
  “reject or yield”; we standardized on yield with reason codes.
- Watchdog callable timeout is *cooperative* (thread join): a hung callable's thread
  leaks until process exit by design; hard-kill applies to argv checks. Documented.
- Multi-process contention on the single-process gate is out of scope (see §1: L0 owns
  cross-process egress control).

## 5. What we ask the reviewer to decide

For each of B1–B4, H1–H4, M1–M2: **closed** or **new finding with failing evidence at
the pinned revision**. Acceptance = the 9 original probes green **plus** any new probe
that demonstrates an observable contract violation at `109e57b`. Requests to reintroduce
persistence beyond the task registry are out of scope per §1. No GitHub repository was
changed by the implementer beyond pushing this fix set; no credentials are involved.
