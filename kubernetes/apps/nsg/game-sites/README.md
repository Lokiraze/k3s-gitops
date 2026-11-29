# Game docs and design

- [Game docs](https://docs.lokiraze.dev/) has one search and navigation for the four games and a single link on Homepage.
- [Design Library](https://design.lokiraze.dev/) composes the player and admin Storybooks. Direct links include `/colony/` and `/colony/admin/`.

Both routes use the internal Envoy gateway. The private Gitea `games/game-sites` publisher supplies the OCI chart and image, which Flux reads using `gitea-registry`.

Flux deploys the sites after these manifests reach `main` and the first chart is published. After reconciliation, verify the Game Docs link on Homepage and open a design preview from the shared sidebar and its direct path.
