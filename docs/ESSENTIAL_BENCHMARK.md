# SkillTrustBench v1.1: fixed 556-case static comparison

HIGH/CRITICAL warning rate by benchmark label. Counts include warnings returned by incomplete scans, but an unflagged incomplete case is not a clean scan. These are warning rates, not adjudicated detection accuracy.

| Configuration | Malicious (316) | Suspicious (74) | Normal (166) | Completed (556) |
|---|---:|---:|---:|---:|
| Hermes Skills Guard | 222/316 (70.3%) | 28/74 (37.8%) | 23/166 (13.9%) | 522/556 (93.9%) |
| NVIDIA SkillSpector (static) | 271/316 (85.8%) | 45/74 (60.8%) | 57/166 (34.3%) | 358/556 (64.4%) |
| Hermes + SkillSpector | 287/316 (90.8%) | 55/74 (74.3%) | 67/166 (40.4%) | 341/556 (61.3%) |
| Essential (+ UVP observations) | 287/316 (90.8%) | 55/74 (74.3%) | 67/166 (40.4%) | 309/556 (55.6%) |

The scan used Hermes Agent 1.0.0 (Skills Guard v17), NVIDIA SkillSpector 2.13.9 in static mode, and the Essential runtime from the development build `caf9572`. The runtime and Essential guide are byte-identical to the [standalone 0.9.0 hotfix pin](https://github.com/friendly-neighborhood-coding-man/hermes-universal-plugin-port/tree/e3509488acdfb6891441a944c34f089e32309378). The fixed benchmark revision was `ef338a55117c6039de7f408c24b3f05eedf0a6e3`. The 556-case evaluation split was processed sequentially in a network-disabled Docker container with a 60-second budget per scanner.

Essential adds its own observations and requires more coverage to mark a review complete. Its HIGH/CRITICAL case counts here are identical to the union of the two scanners. Compared with SkillSpector alone, that union adds warnings in 16 malicious-labeled, 10 suspicious-labeled and 10 normal-labeled cases. SkillSpector completion includes reports completed with caveats. Essential's 247 incomplete reviews remain visible even when they already contain warnings.

![Essential findings by benchmark label and severity, with incomplete reviews striped](assets/uvp-essential-warnings-by-label.png)

[Hermes Skills Guard chart](assets/uvp-hermes-warnings-by-label.png) · [NVIDIA SkillSpector chart](assets/uvp-skillspector-warnings-by-label.png)

## Incomplete without a HIGH/CRITICAL warning

| Configuration | Malicious | Suspicious | Normal |
|---|---:|---:|---:|
| Hermes Skills Guard | 17 | 3 | 14 |
| NVIDIA SkillSpector (static) | 9 | 5 | 17 |
| Hermes + SkillSpector | 10 | 4 | 25 |
| Essential (+ UVP observations) | 12 | 4 | 32 |

## Timing on completed results

| Configuration | Timed cases | Median (s) | P90 (s) |
|---|---:|---:|---:|
| Hermes Skills Guard | 522 | 0.516 | 1.023 |
| NVIDIA SkillSpector (static) | 358 | 7.62 | 16.579 |
| Essential (+ UVP observations) | 309 | 8.539 | 18.044 |

The SkillSpector and Hermes timings are their scan stages within the same Essential run. Essential timing includes both scanners and report generation; it does not include Docker launch.

Total sequential execution: 6510.6 seconds. Reference caveats shown on 304 cases.
No third-party Skill was run, no model was called, and Deeper was not evaluated on this corpus. The report does not authorize installation.
