# Phase 2 Runbook: Deployment, Homelab Stacks & Cutover

Phase 1 built the complete Quarto site on the `quarto-rewrite` branch while leaving `master` (Netlify) untouched. Follow these steps when ready to cut over.

## 1. Cloudflare Pages Setup & GitHub Actions Secrets
1. In Cloudflare Dashboard → **Workers & Pages → Create → Pages** (Direct Upload / project name `badbayesian`).
2. Generate a Cloudflare API token with **Account → Cloudflare Pages → Edit** permission.
3. Add two GitHub repository secrets in `badbayesian/personal_website`:
   - `CLOUDFLARE_API_TOKEN`
   - `CLOUDFLARE_ACCOUNT_ID`
4. Push `quarto-rewrite` to GitHub to verify a preview deployment via `.github/workflows/deploy.yml` (the Wrangler deploy step safely skips with a notice until `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` are configured, so CI stays green while validating `quarto render`).

## 2. Enable Giscus Comments (GitHub Discussions)
1. In GitHub repo settings for `badbayesian/personal_website`, enable **Discussions**.
2. Install the [Giscus GitHub App](https://github.com/apps/giscus) on the repository.
3. Visit [giscus.app](https://giscus.app) to confirm the `Announcements` category works cleanly (matching `blog/_metadata.yml`).

## 3. Deploy Self-Hosted Umami Analytics (Portainer)
1. Reuse the existing isolated `tunnel_public` external network attached to `/cloudflared` on `thebutler` (no path to Home Assistant, Immich, Paperless, Portainer, Authentik, or LAN hosts).
2. Copy `infra/umami/.env.example` values and generate strong random hex secrets (`openssl rand -hex 16` for `POSTGRES_PASSWORD`, `openssl rand -hex 32` for `UMAMI_APP_SECRET`).
3. Deploy `infra/umami/docker-compose.yml` as a Portainer stack (`umami`).
4. In Cloudflare Zero Trust Tunnel (`/cloudflared`), add a Public Hostname:
   - `analytics.badbayesian.io` → `http://umami:3000`
5. Sign in to Umami, change the default admin password immediately, add site `badbayesian.io`, and copy its **Website ID**.
6. Uncomment the Umami `<script>` tag in `includes/head.html` and paste the Website ID. Event tracking (`resume-pdf-download`, `lab-launch`) is already wired on the site.

## 4. Prepare Isolated `labs.badbayesian.io` Network (Portainer)
1. Create the isolated labs network:
   ```bash
   docker network create --driver bridge public-labs
   ```
2. Attach `cloudflared` to `public-labs` and add route rules per demo (`<demo>.labs.badbayesian.io` → `http://<container>:8080`).
3. Add a Cloudflare WAF rate limit rule for `*.labs.badbayesian.io` and optionally gate GPU/Ollama endpoints with Cloudflare Access or Authentik.

## 5. DNS Cutover (Netlify → Cloudflare Pages)
1. Once preview builds on `quarto-rewrite` look right, merge `quarto-rewrite` into `master`.
2. Verify all 7 legacy `/blog/<slug>/` routes, `/resume/resume.pdf`, `/blog/index.xml`, `/labs/`, and `/post/*` 301 redirects.
3. Point `badbayesian.io` custom domain to the Cloudflare Pages project and retire Netlify.
