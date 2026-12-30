# About this release

Praxis was developed in a private repository. This public release is a copy of its state on December 30, 2026, with a new history. The product code is identical. This page lists everything that is different.

## Left out

| What | Why | What remains |
|---|---|---|
| **Benchmark case 6** (`unseen`): its document, expected outcomes and 15 detailed records | The author chose not to publish its content | Its results, costs and log entries, including the unfavourable ones |
| The development smoke test, with its tool, tests and records | About half of it is case 6 | A summary in the [decision log](decision-log.md) |
| The raw log of the live GitHub writes | It links to a private test repository | The [report](live-write-01.md), without the repository's name |
| Finished plans and working instructions | Internal working notes | The [architecture](architecture.md) and the [decision log](decision-log.md) |

Case 6 is fictional. It ended as "blocked" in benchmark 01 and stopped at the brief in the follow-up. In the file lists of the two benchmarks, only the name of its document was replaced. In the reports, statements about its subject and origin were removed.

## Tests

The 7 tests of the smoke test tool were removed with it. Three more tests need case 6. They are marked as skipped, with the reason:

- `tests/benchmark/test_freeze.py`: `test_our_cases_are_consistent[unseen]`
- `tests/benchmark/test_freeze.py`: `test_benchmark_01_was_not_touched`
- `tests/benchmark/test_run.py`: `test_praxis_reads_our_documents_exactly_as_the_benchmark_does[unseen]`

One test was added in their place: `test_published_benchmark_01_records_are_the_originals`. It compares every published file of benchmark 01 with its original checksum.

The commands of the design benchmark that need all cases, such as `freeze` and `report`, do not work in this release.

## References

- **Commit IDs, tags and branches** in the reports refer to the private history.
- Some older texts and one code comment mention plans that are not included.
