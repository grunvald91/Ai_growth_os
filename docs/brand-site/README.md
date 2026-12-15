# ServGo visual brandbook

Self-contained static site: [index.html](index.html). No backend, account, API, model calls, build tools or runtime third-party dependencies. ServGo Soft is the default profile; Air remains the active BookingBot profile. Promo Premium and the new recommended scale are draft directions.

## Preview and tests

From repository root:

```sh
python -m http.server 8765 --bind 127.0.0.1 --directory docs/brand-site
# open http://127.0.0.1:8765/
```

Open the file directly for an offline preview; the clipboard may require HTTPS, and there is a manual copy fallback. Run the browser smoke with Playwright 1.51.0 and Chromium installed: `python scripts/check_servgo_brandbook.py`. The test serves a loopback-only HTTP origin with the deployment CSP, compares all exported tokens and SVGs with their sources, and exercises both themes, keyboard, touch geometry, downloads and copy.

The canonical platform standard is [../servgo-brandbook.md](../servgo-brandbook.md).
The earlier Air brandbook is [services/booking_bot/docs/brand/servgo-air.md](../../services/booking_bot/docs/brand/servgo-air.md), with [its tokens](../../services/booking_bot/docs/brand/tokens.json).
Soft source is app/api/assets/growth-servgo-air.css (PR #607). All three downloadable logo SVGs are the original files from services/booking_bot/docs/brand/logos/; the wordmark variants contain text, not outlined artwork. The header favicon is from services/booking_bot/web/frontend/public/favicon.svg. Onest is the intended typeface; the site deliberately uses installed Onest or system fallback without external font requests. Supply a verified, licensed self-hosted Onest font or official outlined wordmarks before declaring visual parity.

## Deployment — brand.servgo.ru (not yet configured)

Use a separate static virtual host, not a new application route or container. No application reload, database migration, or shared CSS change is required. Do not copy the repository root or this README into the public webroot; publish ONLY index.html. All downloadable assets are embedded. The site currently has noindex, nofollow as it is a draft; this is not access control.

1. Approve public access and merge the reviewed PR. If owner-only access is desired, establish it at the reverse proxy before publication.
2. Confirm the production host, its existing nginx configuration and DNS authority; verify there is no conflicting host or wildcard. Set the brand DNS A/AAAA or CNAME only through the authorized DNS provider, pointing to the existing approved edge. Do not assume IPv6.
3. Stage index.html in /var/www/servgo-brand/releases/<commit-sha>/; verify SHA-256 against the reviewed artifact. Atomically switch /var/www/servgo-brand/current to the release. Retain the previous target.
4. Provision a valid certificate for brand.servgo.ru with the existing certificate-management mechanism. Reuse the server's approved TLS settings. Add only a dedicated brand virtual host. Example HTTP-level config (for an already TLS-terminated origin; not a substitute for public TLS):
```nginx
server {
    listen 80;
    server_name brand.servgo.ru;
    root /var/www/servgo-brand/current;
    index index.html;
    autoindex off;
    add_header X-Content-Type-Options nosniff always;
    add_header Referrer-Policy no-referrer always;
    add_header Content-Security-Policy "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" always;
    location = / { try_files /index.html =404; }
    location = /index.html { try_files $uri =404; }
    location / { return 404; }
}
```
For a public edge, adapt this to the existing HTTPS server block and redirect port 80 to HTTPS, preserving the certificate-renewal path. Do not install the HTTP-only example blindly. Inline scripts/styles are intentional for the self-contained file. The script policy can be tightened by generating SHA-256 hashes of both inline scripts from the exact published bytes; use the tested policy until the hash variant has passed the same browser smoke.
5. Run nginx -t, then reload only nginx if configuration is valid. Confirm HTTPS certificate, HTTP status, correct page/version, downloads and interactions. Verify existing servgo.ru, promo.servgo.ru and Growth endpoints are unaffected. Verify rollback by restoring the previous symlink/config if needed.
6. For automated deployment, use the existing owner-authorized production mechanism with host-key verification, limited permissions, health check and rollback (AGENTS.md). Do not expose secrets or production logs.

No DNS record, certificate, production filesystem or existing virtual host was modified by this PR. No live URL is claimed until these steps have been verified.
