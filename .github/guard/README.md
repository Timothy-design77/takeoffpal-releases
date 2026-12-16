A copy of Estimator's `tools/guard` customer-text checker (rules.py, customer_text.py, gittree.py, allowlist.json) at
the pinned verifier commit named in `.github/workflows/promotion-gate.yml` (GUARD_TOOLS_COMMIT). The Text guard runs
the BASE branch's copy (never the PR's), and the promotion gate fails when this copy differs from that commit's files.
