# Sentinel 0.3.33: validation-readiness package

For an external examiner who is unfamiliar with Sentinel. Everything needed to repeat the documented tests is
here, or in the repository at the same commit, without explanations from the developer.

**Status: assessment by the developer's assistant, not an independent evaluation.** Sentinel is not validated,
certified, approved or compliant with any standard.

| Document | What it is |
|---|---|
| [01 Tool description](01_TOOL_DESCRIPTION.md) | what Sentinel is, processes, data flow, trust boundaries, settings that affect evidence |
| [02 Standards register](02_STANDARDS_REGISTER.md) | applicable public requirements (CFTT, SWGDE, OSAC, NIST, FIPS, RFCs), with citations |
| [03 Forensic claims](03_FORENSIC_CLAIMS.md) | the 14 claims of this version, assumptions, limits and acceptance criteria |
| [04 Requirements and assertions](04_REQUIREMENTS_AND_ASSERTIONS.md) | forensic requirements and test assertions (CFTT structure) |
| [05 Traceability matrix](05_TRACEABILITY.md) | each assertion to code, tests, expected and actual results, status |
| [06 Test plan](06_TEST_PLAN.md) | test plan, design, environment, what is not tested, how to reproduce |
| [09 Historical impact](09_HISTORICAL_IMPACT.md) | what known defects mean for evidence made with earlier versions |
| [10 Findings and limitations](10_LIMITATIONS_AND_FINDINGS.md) | unresolved findings by severity; known limitations |
| [12 Readiness report](12_READINESS_REPORT.md) | the final assessment |
| [13 Addendum for 0.3.34](13_ADDENDUM_0.3.34.md) | the blocking findings after the fixes, re-run on the merged code |

**Results** (`results/`):
* `baseline/`: the full suite on dc33229;
* `video/`, `audio/`, `integrity/`: ground-truth test reports with raw data;
* `independence/`: how independent the verifier is;
* `history/`: earlier versions;
* `selftest/`: the built program's self-test;
* `inventory/`: dependency inventory, CycloneDX SBOM, key binaries' SHA-256, build identification.

**Tests** (`tests/`): the generators, test cameras, scripts and examiner tools, one folder per area. Each report
starts with the commands that reproduce it.

**Related, in the repository:**
* `docs/12_LEDGER_CHAIN_SPEC.md`: the recording-log specification;
* `docs/13_INDEPENDENT_VERIFICATION.md` and `tools/sentinel_verify.py`: the independent verifier;
* `tests/upgrade/`: the upgrade test;
* `docs/HARDENING-2026-12-11.md`, `docs/REVIEW-2026-12-10.md`: the hardening and the last code review.
