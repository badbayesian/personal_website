# Phase 2 Runbook: Deployment, Homelab Stacks & Cutover

Phase 1 built the complete Quarto site on the `quarto-rewrite` branch while leaving `master` (Netlify) untouched. Follow these steps to cut over **`badbayesian.com`** (canonical) and redirect `badbayesian.io` → `badbayesian.com`.

## 1. Cloudflare Pages Setup & GitHub Actions Secrets
1. In Cloudflare Dashboard → **Workers & Pages → Create → Pages** (Direct Upload / project name `badbayesian`).
2. Generate a Cloudflare API token with **Account → Cloudflare Pages → Edit** permission.
3. Add two GitHub repository secrets in `badbayesian/personal_website`:
   - `CLOUDFLARE_API_TOKEN`
   - `CLOUDFLARE_ACCOUNT_ID`
4. Push `quarto-rewrite` to GitHub to verify a preview deployment via `.github/workflows/deploy.yml` (the Wrangler deploy step safely skips with a notice until `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` are configured, so CI stays green while validating `quarto render`).

## 2. Enable Giscus Comments (GitHub Discussions)
1. **Discussions** is already enabled on `badbayesian/personal_website` with the `Announcements` category (matching `blog/_metadata.yml`).
2. Install the [Giscus GitHub App](https://github.com/apps/giscus) on the repository.
3. Visit [giscus.app](https://giscus.app) to confirm the `Announcements` category works cleanly on your `*.pages.dev` preview.

## 3. Deploy Self-Hosted Umami Analytics (Portainer)
1. Reuse the existing isolated `tunnel_public` external network attached to `/cloudflared` on `thebutler` (no path to Home Assistant, Immich, Paperless, Portainer, Authentik, or LAN hosts).
2. Copy `infra/umami/.env.example` values and generate strong random hex secrets (`openssl rand -hex 16` for `POSTGRES_PASSWORD`, `openssl rand -hex 32` for `UMAMI_APP_SECRET`).
3. Deploy `infra/umami/docker-compose.yml` as a Portainer stack (`umami`). *(Already deployed on `thebutler`, Stack ID `71`.)*
4. Once `badbayesian.com` DNS is on Cloudflare, add a Public Hostname in Cloudflare Zero Trust Tunnel (`/cloudflared`):
   - `analytics.badbayesian.com` → `http://umami:3000`
5. **Lock down the Umami admin UI with Cloudflare Access Zero Trust:**
   - Create a **Bypass** application for `analytics.badbayesian.com/script.js` and `analytics.badbayesian.com/api/send` so public visitors can send beacons without logging in.
   - Protect `analytics.badbayesian.com` (dashboard & `/login`) with a Cloudflare Access policy restricted to your email/IdP.
   - Sign in to Umami, change the default admin password immediately, enable Umami's built-in **2FA**, add site `badbayesian.com`, and copy its **Website ID**.
6. Uncomment the Umami `<script>` tag in `includes/head.html` and paste the Website ID. Event tracking (`lab-launch`, etc.) is already wired on the site.

## 4. Prepare Isolated `labs.badbayesian.com` Network (Portainer)
1. Create the dedicated isolated labs network on `thebutler`:
   ```bash
   docker network create --driver bridge public-labs
   ```
2. Deploy a **dedicated `/cloudflared-labs` container** attached solely to `public-labs` (separate from `tunnel_public` and all private homelab networks) and add route rules per demo (`<demo>.labs.badbayesian.com` → `http://<container>:8080`).
3. Add a **Cloudflare WAF rate-limit rule** for `*.labs.badbayesian.com` and optionally gate GPU/Ollama endpoints with Cloudflare Access or Authentik.

## 5. DNS Cutover (GoDaddy → Cloudflare DNS for `badbayesian.com`)
1. `badbayesian.com` currently uses GoDaddy DNS (`ns13.domaincontrol.com` / `ns14.domaincontrol.com`). Add `badbayesian.com` as a zone in Cloudflare, review imported records, and swap nameservers at GoDaddy to Cloudflare's assigned nameservers.
2. Verify preview builds on `quarto-rewrite.badbayesian.pages.dev`, merge PR #1 (`quarto-rewrite` → `master`), and attach `badbayesian.com` (+ `www.badbayesian.com` → 301 apex redirect) to the Cloudflare Pages project.
3. Verify all 7 legacy `/blog/<slug>/` routes, `/blog/index.xml`, `/labs/` (including both OJS simulators), `/about/`, `/resume/`, and `/post/*` 301 redirects.
4. **Redirect `badbayesian.io` → `badbayesian.com`:** Add `badbayesian.io` to Cloudflare DNS and configure a 301 Redirect Rule forwarding `https://badbayesian.io/*` → `https://badbayesian.com/$1`, then retire Netlify.
