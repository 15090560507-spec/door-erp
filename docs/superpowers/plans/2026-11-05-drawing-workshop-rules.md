# Drawing Workshop Rules Implementation Plan

**Approved design:** Place front/back titles above the complete door including transoms. Show frame assembly, selected installation and nonempty glass specification as automatic workshop notes beside manual notes, merge them into CAD without duplicating exact existing lines. Apply 10mm to both LR/top overlaps when detachable hinges first become applicable to outside-opening outer trim or inside-opening inner trim. Preserve subsequent manual values and saved tasks; show nonblocking warnings. Include the user's updated template.dxf unchanged and invalidate in-memory template text when its file version changes.

**Architecture:** Pure frontend rules called on form events, not mount effects; existing CAD note construction remains the single output path. Template cache uses a file signature and lock. No server-side forced overlap rewriting, layout redesign or AI calls.

## Tasks
- [x] Add rule unit tests for entry order, both sides, manual overrides, reopening and nonmatching hinges; add backend tests for title positions, note merging and template replacement.
- [x] Implement `frontend/src/lib/workshopRules.ts`, integrate into DoorForm setter/outer checkbox and show automatic notes plus overlap warnings.
- [x] Fix complete-height title position and template cache in drawing.py; append assembly/installation notes in main.py and update the old metadata-only test expectation.
- [x] Run focused backend/frontend regressions, TypeScript, ESLint and browser checks. Inspect actual DXF titles and updated template.
- [ ] Commit scoped code and user-updated template, push approved branch and provide Tencent update commands. Preserve unrelated account data and files.

## Verification

- Backend: 45 tests passed across workshop rules, drawing input options, preview views, disc panels, reference patterns and glass pattern controls.
- Frontend: 64 library tests passed. TypeScript passed. Targeted ESLint reported zero errors and the existing unused MATERIALS import warning in DoorForm.
- Playwright exercised new drawing entry, outer/inner LR and top recommendations, manual 20/30mm preservation, nonblocking warnings, changing/clearing automatic notes and preservation of manual text. Desktop 1600x1100 and mobile 390x900 inspected, no browser errors or automatic-note horizontal overflow. API responses mocked; no AI calls.
- Real DXFs generated for rectangular and arched 900mm transoms with both view titles verified above the 3000mm total height. Output artifacts and browser screenshots: F:/codex/workshop-rule-artifacts.
- User-updated template.dxf read/audit: AC1027, 49 blocks, 926 modelspace entities, zero errors/fixes. Required ORDER_FORM and peony motif blocks present. File retained without rewriting; SHA256 D40A8F36DA010DF6ECAB89FC8F08FF981C267A046C9189EE5A57AC52AA0E786E.
- No production frontend build or Tencent deployment performed locally. Existing saved overlap values are intentionally not changed on page mount. The server does not force recommended values on direct API requests.

## Tencent Update

```bash
bash <<'EOF'
set -euo pipefail
cd ~/door-erp
BRANCH=feat/semicircle-handles-and-quote-form-improvements
[ "$(git branch --show-current)" = "$BRANCH" ] || { echo "Branch mismatch"; exit 1; }
git pull --ff-only origin "$BRANCH"
sudo docker compose build backend frontend
sudo docker compose up -d --no-deps backend frontend
sudo docker compose restart https-proxy
sudo docker compose ps
EOF
```

If pull reports a locally modified template.dxf, preserve that file and compare it with this approved version rather than discarding local edits. No data or volume cleanup is needed.
