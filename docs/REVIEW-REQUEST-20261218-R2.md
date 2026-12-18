# L2∕L3 hermes-opscore — Review Response (round 6: closure of R5-B1)

> 摘要（中文）：第五輪覆核結案 9 項、 reopening B1（4 支新證物測）。本輪全部採納：
> 交槽前重驗受理、生產配置（注册表＋L0）未完成 startup 一律擋（`not_started`）、
> 有 cron 未給 apply_cron 拒絕啟動、重啟測改走生產配置。新證物測**未改一字**收錄
> （sha256 `dd4b20e018b29d85…5ed69643`），4∕4 綠；全 suite 66 綠。
> 覆核對象 pin：`1935022a477ffb4d355c13bfc00f2e9c84cbfe13`。

**Pinned revision to review:**
`edwei-2021/hermes-opscore@1935022a477ffb4d355c13bfc00f2e9c84cbfe13` (branch `main`)
**Previous review:** `Hermes-L1-L2-L3-Closure-Review-2026-12-18` (pins `109e57b0…`;
verdict: B2∕B3∕B4∕H1∕H2∕H3∕H4∕M1∕M2 **closed**; **B1 open** with four new admission probes).

## Disposition of R5-B1 (all four probes adopted, verbatim)

The four probes are in the repo **byte-for-byte unmodified** as
`tests/test_contract_gaps_r5.py`, sha256
`dd4b20e018b29d85837bf2b2e27e40a844792adbcaae08908a1805d55ed69643` — **4∕4 green**,
run together with the own suite in CI.

| Probe | Fix | Contract now (SPEC §2 受理閘, updated at this revision) |
| --- | --- | --- |
| `test_l0_opened_while_queued_blocks_at_slot_grant` | **Re-admission at slot hand-off**: the instant a waiter is about to receive the free slot, the full admission check re-runs; still blocked ⇒ `Yielded(<current reason>)`, never a `Slot` | 交槽前重驗＝正典；原因碼不變（`breaker_open:<b>` 等） |
| `test_scheduled_job_paused_while_queued_does_not_start` | same re-check path yields `paused` | pause 於排隊期間生效同樣擋交槽 |
| `test_configured_scheduler_requires_startup_before_admission` | **Production configuration = registry + L0 admission together**; in that configuration `run_begin` before a successful `startup()` returns `Yielded("not_started")` (an exception would also have been allowed; we standardized on yield + event `admission_denied`) | 對帳先於受理；`not_started` 為穩定原因碼 |
| `test_startup_cannot_silently_skip_required_cron_reconciliation` | `startup()` raises `OpscoreError("bad_state")` when the desired state contains cron entries and `apply_cron` was not provided — reconciliation can no longer be silently skipped | 有 cron 條目→apply_cron 為 startup 必要參數 |

Additionally (reviewer's note that the process-restart test did not exercise the
production gate): `tests/test_process_restart.py` now runs the **production
configuration** in the replacement process — kill old process → fresh process first
gets `Yielded("not_started")` (gate proven), then `startup()` → new work granted;
event trace asserted `["admission_denied", "slot_begin", "slot_end"]` (zero old memory).

## Verification

```bash
git clone https://github.com/edwei-2021/hermes-opscore.git
cd hermes-opscore
git checkout --detach 1935022a477ffb4d355c13bfc00f2e9c84cbfe13
python3 -m venv .venv && .venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m pytest tests -q                    # expected: 66 passed
.venv/bin/python -m pytest tests/test_contract_gaps_r5.py -q   # expected: 4 passed
```

The four matrix CI legs (ubuntu∕windows × 3.11∕3.13, incl. wheel smoke) for this
revision are linked in the GitHub Actions tab of the pushing commit.

## Scope boundaries (unchanged from R5, which accepted them)

Restart boundary = clean process, no outbox∕replay∕old-slot recovery; single-process
core (L0 owns cross-process egress); no production service entry point (framework
library); watchdog callable timeout is cooperative. Requests beyond these are out of
scope for the release gate.

**Ask:** re-run the four R5 probes at this pin plus the suite; if green, close B1 and
the L2∕L3 contract; otherwise new failing evidence at this pin.
