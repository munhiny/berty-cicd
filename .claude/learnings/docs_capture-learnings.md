# Branch Learnings: docs/capture-learnings

## Mistakes to Avoid

- build-and-push.yml previously used || true on lint and test steps, masking real failures as green builds; fail loudly on any non-zero exit _(PR #15)_ (learned: 2026-12-10, docs/capture-learnings)

## Codebase Insights

- **[cicd]** Default 20-minute workflow timeout kills heavy ML repos (such as berty-body-cloner Torch/scipy suites) mid-test; use 60m audit and 45m build timeouts in build-and-push.yml _(PR #20)_ (learned: 2026-12-10, docs/capture-learnings)
- **[cicd]** Self-hosted ARC runner images lack gcc, causing go test -race to fail; guard -race on command -v gcc and only run npm run build before Go tests when package.json defines a build script _(PR #17, #18, #19)_ (learned: 2026-12-10, docs/capture-learnings)
