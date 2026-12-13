# UVP Essential TS preview

A deterministic single-skill, pre-install static reviewer. It reads a local Skill package and reports findings with file and line evidence. It never runs a Skill, calls a model, fetches URLs, or authorizes installation. This is a standalone preview, not wired into Hermes or the original Essential workflow. Existing stable pins are unchanged. Deeper is reserved for a separate defensive composition-analysis track.

## Try locally

Requires Node.js 24. Run from this directory:

    npm ci --omit=dev --ignore-scripts
    node review.mjs /path/to/local/skill

Dependency installation may use the npm registry; scanning does not. Use a local snapshot and don't edit it during a scan. File reads are bounded. The CLI skips symlinks and entries outside the package. It is not OS-level isolation or a runtime monitor.

Exit 0 means a verdict was returned, not that the Skill is safe. Exit 3 means NOT_ASSESSED; exit 2 means usage error. **Review warnings before installing.** NO_THREATS_FOUND applies only to analyzed scope.

## Evidence on SkillTrustBench v1.1

![Matched warning-rate comparison at the frozen checkpoint](assets/essential-ts-scanner-comparison.png)

![Frozen verdict distribution, including Not assessed](assets/essential-ts-frozen-verdicts.png)

Same 556 packages, matched to previous scans by case ID. The comparison chart omits 74 Suspicious-labeled cases shown in the detailed chart. Thresholds are not severity-equivalent. These are benchmark-label warning rates, not real-world detection or false-alarm rates. The corpus includes development cases.

| Engine and run | Malicious warned /316 | Suspicious warned /74 | Normal warned /166 | Normal not assessed /166 |
| --- | ---: | ---: | ---: | ---: |
| Frozen TS 8903044; full run 5b275b1 | 258 | 38 | 2 | 46 |
| Preview 5bc1c9f; same-corpus remeasurement | 262 | 38 | 2 | 46 |

## Changes after the checkpoint

Two coverage fixes added four Malicious warnings without changing other verdicts.

![Preview verdict distribution after coverage fixes](assets/essential-ts-candidate-verdicts.png)

Only aggregate results and charts are distributed here, not original benchmark packages or private logs. The 18 analyzer files match engine commit 5bc1c9f385ca57a9fb58b25deebf9d41cae6e57a. The review CLI is new for this preview; the benchmark used the analyzer API.

## License and attribution

This component is [Apache-2.0](LICENSE); see [NOTICE](NOTICE) for attribution. This does not change the parent UVP project's MIT license or the separate terms of dependencies.
