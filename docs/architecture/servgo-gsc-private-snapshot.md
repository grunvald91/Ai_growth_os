# Private Search Console snapshots for ServGo Studio

Status: proposed, not enabled. Scope: first-party ServGo articles only. No
change to Search Console permissions, sitemaps, publishing, or other companies.

## Decision

Use the existing authorized Google reader in its current repository. A dedicated
scheduled job requests only the read-only Google scope and sends one small
snapshot to Studio over HTTPS. Do not copy the Google private key or its access
token into Studio. The separate brand report is chat delivery, not a Studio
transport. A long-lived configured bearer is not a suitable refresh mechanism.

Authenticate the sender with a short-lived GitHub Actions OIDC token minted for
this receiver only. Use fixed issuer/JWKS and approved signing algorithm;
validate signature, audience, required timestamps, exact immutable repository
and owner IDs, branch, exact workflow file/ref, and permitted event. Reject
forks, PR jobs and unexpected reusable workflows. No OIDC header overrides,
token or URL chosen by the caller, redirects, request logging or data in CI
artifacts. Reference: [GitHub claims](https://docs.github.com/en/actions/reference/security/oidc).

## Contract and authorization

- First slice reports finalized Search Analytics for the default 28-day Studio
  period. Dates represent Google's reporting timezone, not run time. The
  sender does not send queries, geography, or other tenants' metrics.
- Sender restricts URLs to the approved public first-party blog. Receiver fixes
  the product from config (never accepts a product ID from the caller), and
  matches every row to its own current published canonical URLs. Limit request
  bytes and row count; reject malformed numbers, duplicate URLs and unapproved
  URLs. Do not treat omitted rows as zero. Preserve existing status/coverage
  semantics; a valid empty export is distinct from an absent or stale export.
- Store only normalized page totals, finalized date bounds, coverage metadata
  and ingestion timestamps in private storage. Replacing the same snapshot is
  allowed only idempotently; reject older exports overwriting newer ones and
  enforce replay protection atomically with the write. Keep only the most recent
  windows needed by the UI. Do not copy the data to a public sitemap or feed.
- Serve through the existing authenticated company-scoped report. Do not
  present a 28-day snapshot as a different date range. Keep existing provider
  contracts and controls intact; do not broaden to external tenant properties.
  Google URL Inspection is a separate capability; snapshot ingestion does not
  imply live URL inspection or indexing.

## Release gates

1. Receiver tests with synthetic payloads and locally signed test tokens:
   reject wrong issuer/audience, expiry, altered body attempts under replay,
   wrong repository/workflow/ref/event, malformed and cross-tenant rows, and
   stale/duplicate submissions; confirm unauthorized readers cannot read it.
2. Sender tests using mocked Google and receiver, including empty finalized
   result, failure without upload, wrong host/redirect refusal, and absence
   of metrics and credentials from logs. Limit job to trusted branch and pin
   any third-party actions by commit.
3. Deploy receiver disabled first, then validate auth handoff with synthetic
   metrics in a test environment, not a real Studio report. Enable only the
   ServGo pilot after both sides pass. Verify the owner sees correct dates and
   that a different company cannot see the data. Disable the exporter and
   ingestion independently to roll back.
