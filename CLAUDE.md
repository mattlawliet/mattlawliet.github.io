# matt-dev-web

Matt's portfolio + commissions site, live at https://mattlawliet.github.io/. Read README.md first.

## Rules
- Static, GitHub Pages, no build step. Push to `main` deploys.
- Never edit `p/` or anything between `<!-- x:start -->`/`<!-- x:end -->` markers in index.html: `sync.py` owns them. Edit index.html outside the markers, then run `./sync.py` (also refreshes cache keys and p/ pages).
- Keep: tagline "Building tools that actually work the way they should.", rarity tiers (common, uncommon 25+, rare 100+, epic 200+), the Minecraft touches (models, tooltip, menu-style buttons).
- After visual changes: Lighthouse accessibility, SEO and best practices should stay at 100. Text contrast at least 4.5:1, no text under 12px.

## Tone
- Friendly, direct, a little playful. Short sentences, plain verbs, sentence case.
- Talk to server owners, not developers: what it does for their server first, the spec second.
- No corporate fluff ("solutions", "leverage", "passionate"). No exclamation marks in a row.
- Commissions copy: concrete about what to send and how long it takes; prices are "contact for a quote" until Matt says otherwise.
