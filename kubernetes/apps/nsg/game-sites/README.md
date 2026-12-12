# Game docs and design

- [Game docs](https://docs.lokiraze.dev/) has one search and navigation for the four games and a single link on Homepage.
- [Design Library](https://design.lokiraze.dev/) composes the player and admin Storybooks. Direct links include `/colony/` and `/colony/admin/`.

Both routes use the internal Envoy gateway. Each game's **Publish game site** workflow packages its Markdown, assets, and Storybooks on changes to `main`. Colony also builds the shared Storybook manager. Flux fetches the four content bundles from the private Gitea registry using `gitea-registry`.

The Deployment combines the bundles into one Zensical site and serves both sites with Nginx. The docs homepage links to all four games at startup, and each section fills in after its first publish. A failed refresh leaves the last successful build serving.

Use `kubectl -n nsg get ocirepositories` to check whether artifacts have arrived and `kubectl -n nsg logs deploy/game-sites -c sync` to check the site build. Verify the Game Docs link on Homepage and open a Storybook preview from the shared sidebar and its direct path.
