# Public marketing site (`site/`)

Static landing for GitHub Pages → **https://tqdaemon.dev/**.
**Not** the operator/help tree under `docs/`.

## Enable Pages (maintainer)

GitHub’s branch Source only allows `/` or `/docs` — not `/site`. This repo deploys
`site/` via `.github/workflows/pages.yml` (Actions).

1. Push `site/` + the workflow to public `main` (via house publish; ask before `--i-mean-it`).
   `pages.yml` deploys on push to `site/**` (and on manual `workflow_dispatch`).
2. Repo **Settings → Pages**: Source = **GitHub Actions**.
3. Confirm https://wwylon.github.io/tqdaemon/ still works until DNS is live.
4. **Custom domain:** Settings → Pages → Custom domain = `tqdaemon.dev` (enforces HTTPS).
   The `CNAME` file in this folder is also deployed for apex/www routing.
5. `gh repo edit wwylon/tqdaemon --homepage https://tqdaemon.dev/`
6. **Settings → Social preview**: upload `../docs/assets/social.jpg`.
7. [Google Search Console](https://search.google.com/search-console): add URL-prefix
   `https://tqdaemon.dev/`, verify (HTML file already under `site/` if previously issued),
   submit `https://tqdaemon.dev/sitemap.xml`, URL Inspection on `/`.

## DNS (human — registrar)

Point **`tqdaemon.dev`** at GitHub Pages (no VPS):

| Host | Type | Value |
|------|------|--------|
| `@` (apex) | `A` | `185.199.108.153` |
| `@` | `A` | `185.199.109.153` |
| `@` | `A` | `185.199.110.153` |
| `@` | `A` | `185.199.111.153` |
| `www` | `CNAME` | `wwylon.github.io` |

Optional IPv6: GitHub’s current `AAAA` set in their [Pages custom domain docs](https://docs.github.com/en/pages/configuring-a-custom-domain-for-your-github-pages-site).
After DNS propagates, tick **Enforce HTTPS** in Pages settings.

Keep `wwylon.github.io/tqdaemon/` until the custom domain returns HTTP 200.

`icon.png`, `social.jpg`, `demo.gif` and `screens/` are copies of `docs/assets/`, written by `scripts/record_screens.py`.
