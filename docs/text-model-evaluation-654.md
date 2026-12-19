# ServGo text model audit (#654)

Use this runner to compare roles before changing production assignments. It does
not change router state, contact a production server, use customer input, or
exercise media/ASR providers. The booking fixture tests **text after** recognition.

- P0: the existing Growth production inventory is in Actions run 50471372615.
  The artifact records enabled runtime router revision 6, 9 configured profiles and
  44 route entries; it also reports explicit Growth defaults outside the router.
  Verify BookingBot's independent effective text overrides separately; a source
  default is not evidence of its production assignment.
- P1: the existing Premium comparison is in Actions run 50471793767. The four
  scenarios favour Sol preliminarily. Pricing in the audit was an estimate, not
  observed billing or a contract price.
- P2: five equally presented synthetic scenarios across up to 14 exact catalog
  IDs. Model discovery does not count as a completion. There is no fallback,
  no retry after a timeout, no reason to invent token counts, and a hard limit
  of 70 calls and 512 output tokens/request. Unknown catalog IDs are listed in
  the requested/available contrast, not guessed; schema and factual checks are
  separate. The result is a shortlist input, not evidence of Russian prose
  quality or a production rollout decision. Review content quality separately
  against representative consented or synthetic outputs before a migration.
- P3/P4/P5: compare provider-reported usage against one approved regional billing
  table (record date/plan, use observed charges if available), retain current
  role/fallback policies until evidence passes, apply a version-checked small
  change with a captured router revision/rollback, then verify actual reported
  model and the corresponding text workflow. No automatic mutation here.

PR Actions use a local test fixture and no credentials. For the live phase,
review the workflow on the repository default branch. Configure the
`text-model-eval` GitHub environment to allow only that branch and require a
reviewer, with only `TEXT_MODEL_EVAL_CLAUDEHUB_KEY`, a dedicated evaluation
credential. The repository owner can then dispatch with `run_live=true`.
Never paste the key into chat, pass it to PR code, or substitute a production
SSH credential. If the key is absent the workflow reports the blocker and makes
no provider request.
