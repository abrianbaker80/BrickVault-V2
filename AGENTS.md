# BrickVault V2 agent instructions

Work in the independent BrickVault V2 repository. Before editing or using GitHub, verify the repository root, branch, origin, index and existing changes. Preserve unrelated files and their history. Stage exact authorized paths and report any conflicting or residual work.

## Scope and authority

M0 and M1 are accepted. The owner authorized M2's isolated technical foundation. Workbench governs navigation and visual design, and Vue 3 with TypeScript is the frontend. Follow the approved plan through routine implementation, fixes, verification, independent review and protected repository checkpoints. Escalate when a major decision is required, including changes to authority, release scope, consequential product or accounting rules, material visual design, protected controls, production infrastructure or unapproved spend. Give the recommendation, alternatives, consequences, affected requirements and exact action awaiting a decision. [Master plan](docs/architecture/MASTER_PLAN.md) · [Feature matrix](docs/architecture/FEATURE_MATRIX.md) · [Decision register](docs/architecture/DECISIONS.md)

Keep V1, its data, infrastructure, hardware and installed application outside the V2 build and test environment. Production deployment, migration of live data, physical device operations and live provider access require specific authorization. Use fictional examples in public materials. Keep credentials, customer records, real store figures, private local paths and private session traces out of files, issues, PRs and logs.

Install missing required tools in the intended environment. Diagnose and correct the root cause of a failure and verify the change through the normal workflow. If a workaround is necessary, explain the constraint and tradeoffs and obtain explicit owner approval first.

## Business rules

BrickVault owns the stock record and publishing decisions. Use one authorized BrickLink publisher. Reconcile uncertain writes or conflicting observations before publishing again. Track physical on-hand stock, reservations, unavailable stock, sellable stock and marketplace quantities separately. Reserve a valid order obligation. Picking and packing retain physical custody. Confirmed carrier handoff reduces both physical on-hand and the reservation. Verify the location and condition of canceled picked or packed stock before releasing it for sale.

Use identifiable receipt-layer costs wherever possible and documented FIFO for genuinely mixed units. Carry unknown cost explicitly and report cost-basis coverage. Preserve cost conservation and audit evidence through every stock movement. Feature acceptance requires a complete working workflow and its evidence.

## Delegation and review

Use the project roles defined in `.codex/`. The Architect assigns approved work, inspects the actual changes, reconciles evidence and brings owner decisions forward. The Builder implements a bounded assignment, verifies it and reports the exact diff or commit. An independent Reviewer examines the diff and requirements directly, reports findings and verifies each correction. The Builder cannot accept its own work. A shared GitHub login may record a review verdict with the reviewed commit and the reviewer's role.

Define the assignment's objective, writable paths, verification and stop condition. Limit concurrent spawned agents to two unless the owner approves a measured change. Run implementation and independent review sequentially in a shared worktree. Isolate overlapping edits and coordinate Git operations. Use the included Codex allowance and check available limits and billing when exposed. Pause before unapproved paid execution.

## Issues, protection and checkpoints

Use repository checks for documentation and fast API tests plus the affected browser workflows while editing Workbench. Before merge, run the full product suite for shared behavior, migrations, verification code and unclassified product changes. After merge, use the startup and sign-in check when GitHub verifies prior qualification on the exact integrated tree. [Workbench test cadence](docs/verification/m2-foundation.md#choose-checks-for-a-change)

Routine releases use the nightly offsite backup schedule and retain product, migration and staged rollback checks. Before a migration or bulk data change, record a fresh locally verified encrypted capture and retain the matching rollback state. Scheduled publication keeps its normal provider and integrity checks. Run dedicated backup tests, provider recovery checks and restore drills at major milestone checkpoints. [Backup and release cadence](docs/verification/m2-hosted-backups.md#routine-releases-and-changes-to-stored-data)

Manage routine authorized GitHub and documentation work. Open or reuse the milestone and issue, then link requirements, branch, pull request, reviewed commit, independent review, local checks and hosted CI. Keep the plan, matrix, decision register and changelog accurate.

Use feature branches and pull requests. Verify current required checks and the effective protections before any authorized merge. Keep `main` protected against direct pushes, deletion and force pushes. Treat a failed or unenforceable gate as an open checkpoint requirement. Preserve the candidate and describe what blocks it. Use the [M0 setup](README.md#m0-setup) for local verification.

After a protected merge, fetch and reconcile the local, remote-tracking and GitHub `main` commits. Close requirements only when their evidence is complete. Keep incomplete requirements traceable on the issue, with the missing proof or owner decision identified. Milestone transitions within the approved plan use these same checks.
