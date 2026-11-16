# Production Confirmation Implementation Plan

**Goal:** Add an A-only independent production confirmation page, fix trim defaults, blank assembly selection and floating-preview resizing.
**Architecture:** Production data lives in a separate SQLite store under DATA_DIR, keyed by drawing task ID, with optimistic revisions and audit history. Dedicated API verifies UID A on both reads and writes. Drawing parameters and CAD geometry remain independent.
**Tech Stack:** FastAPI/Pydantic/SQLite, Next App Router/React/TypeScript, existing lucide icons and authenticated axios client.
**Approved design:** Independent page (user approved Nov 16), launched after Quote; saving a dirty/new drawing requires confirmation first. Return opens the same drawing. Surface defaults to straight grain. Front/back physical sheet composition is independent of drawing pattern regions. No production workflow/status transition or AI call.

## Tasks
- [x] Update workshopRules and tests: only opening-side trim gets 10mm; other side starts at 20mm. Track automatic assignments so changing direction restores only generated defaults, not manual overrides. Empty assembly creates no note; retain saved selections.
- [x] Update floatingPreview and DrawingFormWorkspace: right anchored until manually moved; viewport zoom/resize preserves right anchoring; four corner handles with proper cursor, bounded dimensions and opposite-corner anchoring; preserve docking and canvas gestures.
- [x] Add production_confirmation.py: bounded typed fields, A-only GET/PUT, seed existing hardware and lock height only on first draft; separate SQLite document/audit transaction with expected revision and 409 conflicts. Task must exist. No generic task endpoint exposes production data.
- [x] Add production-confirmation page: sections for trim/frame skins, skeleton, front/back skins and composition, front/back handles, hinges, lock height and reinforcement notes. Load/error/retry/save/conflict/dirty-leave states; disable edits during save. Link back to original drawing.
- [x] Add DrawingFormActions button and dashboard navigation: A only, after Quote and before Save. Prompt/save before opening. Detect edits made during saving before navigating. Deep link returns to task with existing role checks.
- [x] Verify isolated backend permissions/storage/defaults/concurrency tests; frontend rule/geometry unit tests; tsc; targeted eslint; Playwright desktop/mobile interactions including resizing and round-trip save. Inspect screenshots.
- [x] Review diff and commit only scoped changes. Implementation `50005ae` pushed to `feat/semicircle-handles-and-quote-form-improvements`; Tencent update commands provided below. User database and unrelated template files remain untouched.

## Acceptance Examples
`outside + outer + inner + detachable` => outer 10/10, inner 20/20; reverse opening => inner 10/10, outer generated values restore20. Explicit custom overlap remains and is warned only on the opening side.
`GET/PUT /api/production-confirmations/{task_id}` with UID B/admin =>403, A=>200; missing task=>404; stale revision=>409 with no overwrite. First successful save increments revision0 to1; reopening returns saved fields despite later drawing changes.
`frame_assembly=""` validates and contributes no workshop note. Existing nonempty assembly stays intact.
`viewport.resize` while default-docked-right keeps a16px right inset; pointer drag moves window; any corner can resize without crossing screen boundaries or changing CAD scale parameters.

## Verification
- 49 backend tests passed: production confirmation permissions, transaction conflicts, persistence/reopen, source isolation; drawing options, workshop rules, CAD preview, disc panel, reference patterns and glass controls.
- 67 frontend pure-function tests passed. TypeScript and targeted ESLint passed. Next production build includes `/production-confirmation`.
- `frontend/tests/production-confirmation.cjs` passed with mocked HTTP: A/B visibility, unsaved drawing prompt, save/return/reopen, production conflicts retain inputs, blank assembly, side-specific trim defaults, viewport right anchoring and all four resize corners. No AI calls or real orders changed.
- Screenshots inspected at `F:/codex/production-confirmation-browser/production-desktop.png`, `production-mobile.png`, `floating-default.png`.
- SQLite data and revision history live at `DATA_DIR/production_confirmations.db`, covered by the existing Docker data bind mount. Confirmation data does not modify CAD or start production. Historic untracked 10mm overrides are not retroactively rewritten.

## Tencent Update
```bash
bash <<'EOF'
set -euo pipefail
cd ~/door-erp
BRANCH=feat/semicircle-handles-and-quote-form-improvements
[ "$(git branch --show-current)" = "$BRANCH" ] || { echo "Branch mismatch; stop"; exit 1; }
git pull --ff-only origin "$BRANCH"
git merge-base --is-ancestor 50005ae HEAD
sudo docker compose build backend frontend
sudo docker compose up -d --no-deps backend frontend
sudo docker compose restart https-proxy
sudo docker compose ps
EOF
```
Cloud deployment has not been run by the agent. Refresh the browser after deployment. Do not discard server-local changes if pull reports conflicts.
