# Court-readiness documentation

| Document | Purpose |
|---|---|
| [validation-plan.md](validation-plan.md) | Methodology: requirements, test cases, ground truth, acceptance criteria, repeatability |
| [known-limitations.md](known-limitations.md) | What the tool does not do or does only partly |
| [user-manual.md](user-manual.md) | User manual outline (Processor and Examiner workflows) |
| [sop.md](sop.md) | Standard Operating Procedure draft |
| [third-party-components.md](third-party-components.md) | Components and licences (`python tools/validate.py --components`) |
| [release-policy.md](release-policy.md) | Versioning, releases, update channels; procedure in [../RELEASE.md](../RELEASE.md) |
| [reference-datasets.md](reference-datasets.md) | Validation against public reference images (DFTT, NIST CFReDS/CFTT, DFRWS, mobile): datasets, answer-key sources, how to run, results |
| [section63-notes.md](section63-notes.md) | Section 63 BSA certificate template: sources, assumptions, open legal points |

Tools: `python tools/validate.py` (validation report), Examiner › Tools › Court readiness (integrity panel,
certificate draft, validation runner). Engine: `validation/engine.py`; data: `validation/datasets/`.
