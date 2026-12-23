# Search-table regression tests

Run the normal native suite, or isolate the tests with:

```sh
testbin=bin/Dist-linux-x86_64/Storm-Test/Storm-Test
"$testbin" '[TTProbe]'
"$testbin" '[SearchHistory]'
```

The TT group covers actual full-search and quiescence probe cutoffs, depth
and bound eligibility, mate-distance conversion across plies, replacement,
distinct rule-state keys, and a cold/warm/cleared immediate-mate search.
The history group covers two continuation lags, promotions and recaptures,
signed gravity/saturation, ordering without changing the legal move set,
cutoff rewards and penalties, per-thread resets, and repetition boundaries.

## Explicit diagnostics (currently fail on codex)

These assert the *desired* invariants rather than making the current defect
a requirement of ordinary CI. Run each separately. The fixtures are
deterministic; none measures how often a failure occurs in games.

| Filter | What it checks |
| --- | --- |
| `[TTKnownIssue]` | A validated slot should remain a coherent snapshot. A sequential interleaving probes A (+123), replaces it with B (−456), then reads through A's retained pointer and obtains B's value. A separate synthetic zero-key probe reports a hit on a cleared slot. No legal zero-key position is claimed. |
| `[history-cutoff-diagnostic]` | A cached lower bound for a noncapturing promotion incorrectly rewards quiet history (+288), including killer and countermove. A separately seeded move-less upper bound penalizes an empty a1 sentinel; ordinary positive-depth reachability of this second case is not established. |
| `[history-evasion-diagnostic]` | Internal depth-3 PV search in `4r3/8/8/8/8/2k5/8/4K3 w - - 1 2` after ...Re8+: Kd1 and Kf1 are ordered first; Kf2 is a legal third evasion. With one continuation row missing, score 0 in the other row searches all three; −1 searches only two. The normal neutral control checks the legal set, order and count. This isolates pruning, not the quality of Kf2 or the cause of an unrelated game loss. |

A future production fix should promote its repaired diagnostic into the normal
suite. For TT changes, compare equal Hash bytes at one and multiple threads;
record entry size, slot count, fixed-root NPS and paired game scores. A 16-byte
entry gives 2,097,152 slots at 32 MiB. Because the allocator rounds slots down
to a power of two, 24 or 32 bytes gives only 1,048,576 slots at the same Hash.
An equal-slot sensitivity test can help explain a change, but cannot replace the
equal-byte test. Verify wide-atomic code generation on each deployment target
before attributing a slowdown to search.
