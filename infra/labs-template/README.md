# `labs.badbayesian.com` Isolated Demo Template

Use this blueprint whenever a blog post needs a **live server backend** (large datasets, native C/Numba solvers, or local Ollama/GPU) instead of browser-side `{ojs}` or `marimo WASM`.

## Security Checklist
- [ ] Run on a dedicated external Docker network (`public-labs`) with **no route** to LAN services (Home Assistant, Immich, Paperless, Portainer, NAS admin).
- [ ] Keep `user: "10001:10001"`, `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, `pids_limit`, `cpus`, and `mem_limit`.
- [ ] Expose only through a dedicated `/cloudflared-labs` container on `public-labs` (separate from `tunnel_public`; never open router ports).
- [ ] Add Cloudflare WAF rate-limiting rules (and Cloudflare Access / Authentik for expensive GPU or LLM endpoints).
- [ ] Never bind-mount host secrets, Docker sockets, or personal media directories.

## Swapping Frameworks
- **marimo:** Replace `app.py` and keep `Dockerfile.marimo` (or export static WASM with `marimo export html-wasm app.py -o out/` to host free on Cloudflare Pages!).
- **PyShiny / Shiny:** Run `shiny run --host 0.0.0.0 --port 8080 app.py`.
- **Streamlit:** Run `streamlit run app.py --server.port 8080 --server.address 0.0.0.0 --server.headless true`.
- **FastAPI:** Run `uvicorn main:app --host 0.0.0.0 --port 8080 --proxy-headers`.
