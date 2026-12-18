# L2∕L3 hermes-opscore — Review Response (round 7: closure of R6 queue cleanup)

> 摘要（中文）：第六輪覆核 reopened B1（交槽拒批者滯留佇列頭部→卡死後續新工作）。
> 全採：拒批∕逾時者一律**持鎖出佇列＋notify_all**；佇列清理∕喚醒義務寫入 SPEC；
> 新證物測未改一字收錄（sha256 `a8cb51bc8328d29d…c274b8b04`）1∕1 綠；全 suite 67 綠。
> **本輪開始 pin＝push 頭**，CI run 的 head_sha 與 pin 完全一致（覆核上一輪之疑點已消）。
> 覆核對象 pin：`0134ed2c456fd2e48e1c01b8e6afdb1f12b0a70c`。

**Pinned revision to review:**
`edwei-2021/hermes-opscore@0134ed2c456fd2e48e1c01b8e6afdb1f12b0a70c` (branch `main`)
**CI at this exact pin (head_sha identical):**
https://github.com/edwei-2021/hermes-opscore/actions/runs/50325001913 (four legs, success)
**Previous review:** R2-pin closure review (pin `1935022a…`; B2–B4∕H1–H4∕M1–M2 closed,
B1 open with queue-lifecycle defect).

## Disposition of R6 (adopted, probe verbatim)

`tests/test_contract_gaps_r6.py` — byte-for-byte the review file, sha256
`a8cb51bc8328d29d4be9a78a14b252c7a44b55f57b756293401ca98c274b8b04` — **1/1 green** in CI.

| Reviewer point | Fix (same functions, no new subsystem) |
| --- | --- |
| Denied head waiter returned `Yielded` without popping its heap entry or waking others ⇒ stale entry blocks later same-priority work (`slot_timeout`), `is_idle()` false | At slot hand-off denial: `heapq.heappop` of the head entry **while holding the condition lock**, then `notify_all()`, then return. Reviewer's "check other waiter-removal paths": the timeout path also gains `notify_all()` (a timed-out head that leaves the queue must let the next waiter be evaluated immediately). |
| SPEC promise | SPEC §2 受理閘 adds the **queue-cleanup∕wakeup obligation**: every non-granting exit path (hand-off denial, timeout) removes under lock and `notify_all()`; `is_idle()` must reflect an empty queue. |

## Verification

```bash
git clone https://github.com/edwei-2021/hermes-opscore.git && cd hermes-opscore
git checkout --detach 0134ed2c456fd2e48e1c01b8e6afdb1f12b0a70c
python3 -m venv .venv && .venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m pytest tests -q                          # expected: 67 passed
.venv/bin/python -m pytest tests/test_contract_gaps_r5.py -q # expected: 4 passed
.venv/bin/python -m pytest tests/test_contract_gaps_r6.py -q # expected: 1 passed
```

## Scope boundaries (unchanged, repeatedly accepted)

Clean-process restart; no outbox∕replay∕old-slot recovery; single-process core; no
production service entry point. Nothing in this round adds persistence.

**Ask:** re-run at this pin; if green, close B1 and the L2∕L3 contract; otherwise new
failing evidence at this pin.
