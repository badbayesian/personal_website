# badbayesian's Blog

Live site: [badbayesian.io](https://badbayesian.io)

Built with [Quarto](https://quarto.org/) using a custom **Hybrid Editorial + Visual Card** theme (**T1 · Ruby & Gold** (Lush Viridian Dark / Racing Green Velvet Light), `Newsreader` + `Inter` + `JetBrains Mono`), deployed to **Cloudflare Pages** via GitHub Actions with optional isolated homelab demos on `labs.badbayesian.io` and self-hosted **Umami** analytics.

## Local Preview

```bash
quarto preview
```

To build the static site into `_site/`:

```bash
quarto render
```

## Writing a New Post (`.ipynb` or `.qmd`)

1. Copy `blog/_template-notebook/index.ipynb` to `blog/<your-slug>/index.ipynb` (or create `index.qmd` / `index.md`).
2. Remove `draft: true` from the frontmatter cell and set `title`, `date`, `description`, `categories`, and optional `image`.
3. Run `quarto render` locally once. Because `execute.freeze: auto` is enabled in `_quarto.yml`, Quarto caches executed outputs in `_freeze/` — commit `_freeze/` alongside your post so CI deploys fast without needing Python or R installed.

## Theme Customization

- **Light/Dark color tokens:** [styles/kilim-light.scss](styles/kilim-light.scss) and [styles/kilim-dark.scss](styles/kilim-dark.scss)
- **Light Mode navbar style switcher:** Change `$light-navbar-style` in `styles/kilim-light.scss` (`"dyed"` | `"stripe"` | `"clean"`).
- **Card templates:** [templates/blog-cards.ejs](templates/blog-cards.ejs) and [templates/labs-cards.ejs](templates/labs-cards.ejs)

## Phase 2 Homelab Blueprints

See [docs/PHASE2_SETUP.md](docs/PHASE2_SETUP.md), [infra/umami/](infra/umami/), and [infra/labs-template/](infra/labs-template/).

## License

Blog posts are released under a [Creative Commons Attribution-ShareAlike 4.0 International License](https://creativecommons.org/licenses/by-sa/4.0/).
