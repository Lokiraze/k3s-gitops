import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import ssl
import subprocess
import tarfile
import tempfile
import time
from urllib.parse import quote
from urllib.request import Request, urlopen


GAMES = {
    "colony": ("colony", "Colony"),
    "tactics": ("tactics-battle-arena", "Tactics Battle Arena"),
    "tds": ("top-down-shooter", "Top Down Shooter"),
    "steamtactics": ("steamtactics", "SteamTactics"),
}
GITEA = "https://git.noshamegames.com/games"
SOURCE_CONTROLLER = "http://source-controller.flux-system.svc.cluster.local"
SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
CONFIG = Path("/config")
SITE = Path("/site")


def available_artifacts():
    namespace = (SERVICE_ACCOUNT / "namespace").read_text().strip()
    token = (SERVICE_ACCOUNT / "token").read_text().strip()
    tls = ssl.create_default_context(cafile=SERVICE_ACCOUNT / "ca.crt")
    artifacts = {}
    for slug in GAMES:
        name = f"game-sites-{slug}"
        url = (
            "https://kubernetes.default.svc/apis/source.toolkit.fluxcd.io/v1/"
            f"namespaces/{namespace}/ocirepositories/{name}"
        )
        request = Request(url, headers={"Authorization": f"Bearer {token}"})
        with urlopen(request, context=tls, timeout=10) as response:
            artifact = json.load(response).get("status", {}).get("artifact")
        if not artifact:
            continue
        path = PurePosixPath(artifact["path"])
        if path.parent != PurePosixPath("ocirepository", namespace, name) or path.suffix != ".gz":
            raise ValueError(f"Unexpected Flux artifact path for {name}")
        artifacts[slug] = artifact
    return artifacts


def extract_file(member, destination):
    if not (member.isfile() or member.isdir()):
        raise tarfile.FilterError(f"Expected a regular file or directory: {member.name}")
    return tarfile.data_filter(member, destination)


def download(artifact, destination):
    url = f"{SOURCE_CONTROLLER}/{quote(artifact['path'])}"
    with tempfile.TemporaryFile(dir=destination.parent) as archive:
        with urlopen(url, timeout=30) as response:
            shutil.copyfileobj(response, archive)
        archive.seek(0)
        digest = hashlib.file_digest(archive, "sha256").hexdigest()
        if f"sha256:{digest}" != artifact["digest"]:
            raise RuntimeError(f"Digest mismatch for {artifact['path']}")
        archive.seek(0)
        with tarfile.open(fileobj=archive, mode="r:gz") as bundle:
            bundle.extractall(destination, filter=extract_file)


def add_edit_link(source, target, repository, source_path):
    markup = source.read_text(encoding="utf-8").rstrip()
    if repository == "top-down-shooter":
        markup = markup.replace(
            "](../../charts/tds/README.md)",
            f"]({GITEA}/{repository}/src/branch/main/charts/tds/README.md)",
        )
        # Zensical collapses repeated hyphens in heading IDs.
        for anchor in (
            "exit--extraction-system",
            "betrayal-detection--branding",
            "pvp-combat--kill-inheritance",
            "skill--throw-cooldowns-full-multiplier",
        ):
            markup = markup.replace(f"#{anchor})", f"#{anchor.replace('--', '-')})")
    link = f"{GITEA}/{repository}/_edit/main/{quote(source_path.as_posix())}"
    target.write_text(f"{markup}\n\n[Edit this page in Gitea]({link})\n", encoding="utf-8")


def require_files(directory, *names):
    for name in names:
        path = directory / name
        if not path.is_file() or path.stat().st_size == 0:
            raise RuntimeError(f"Expected a nonempty {path}")


def prepare_sites(bundles, stage):
    design_url = os.environ["DESIGN_URL"]
    content = stage / "content"
    content.mkdir()
    landing = ["# No Shame Games Docs", "", "Game design, rules, and development notes.", ""]
    design = stage / "design"
    hub = bundles / "colony/storybook-hub"
    if (bundles / "colony").is_dir():
        require_files(hub, "index.html", "index.json")
        shutil.copytree(hub, design)
    else:
        design.mkdir()
    for slug, (repository, title) in GAMES.items():
        bundle = bundles / slug
        game_docs = content / slug
        game_index = game_docs / "index.md"
        landing.append(f"- [{title}]({slug}/index.md)")
        if not bundle.is_dir():
            game_docs.mkdir()
            game_index.write_text(
                f"# {title}\n\nDocs will appear after the game's first publish.\n",
                encoding="utf-8",
            )
            continue
        shutil.copytree(bundle / "docs", game_docs)
        pages = sorted((bundle / "docs").rglob("*.md"))
        if not pages:
            raise RuntimeError(f"No Markdown files in {slug} docs")
        for page in pages:
            source_path = page.relative_to(bundle)
            add_edit_link(page, game_docs / source_path.relative_to("docs"), repository, source_path)
        if slug == "steamtactics":
            for name in ("DESIGN.md", "RULES.md"):
                add_edit_link(bundle / name, game_docs / name, repository, Path(name))

        if not game_index.exists():
            links = [
                f"- [{page.stem.replace('-', ' ').title()}]({page.name})"
                for page in sorted(game_docs.glob("*.md"))
            ]
            links.extend(
                f"- [{page.parent.name.replace('-', ' ').title()}]({page.relative_to(game_docs)})"
                for page in sorted(game_docs.glob("*/README.md"))
            )
            game_index.write_text(
                "\n".join([f"# {title}", "", f"[Storybook previews]({design_url}/{slug}/)", "", *links, ""]),
                encoding="utf-8",
            )
        storybook = bundle / "storybook"
        require_files(storybook, "index.html", "index.json", "admin/index.html", "admin/index.json")
        shutil.copytree(storybook, design / slug)
    if hub.is_dir():
        landing.extend(["", f"[Design Library and Storybooks]({design_url}/)"])
    landing.append("")
    (content / "index.md").write_text("\n".join(landing), encoding="utf-8")
    shutil.copyfile(CONFIG / "zensical.toml", stage / "zensical.toml")
    subprocess.run(["zensical", "build", "--clean"], cwd=stage, check=True, timeout=120)
    require_files(stage / "docs", "index.html", "search.json", *(f"{slug}/index.html" for slug in GAMES))


def refresh(artifacts):
    current = SITE / "current"
    revisions = {slug: artifact["digest"] for slug, artifact in artifacts.items()}
    published = current / "revisions.json"
    if published.exists():
        previous = json.loads(published.read_text())
        # Keep serving previously published games if an artifact becomes unavailable.
        if previous == revisions or previous.keys() - revisions.keys():
            return

    stage = Path(tempfile.mkdtemp(dir=SITE, prefix="build-"))
    next_site = SITE / "next"
    try:
        with tempfile.TemporaryDirectory(dir=SITE) as bundle_dir:
            bundles = Path(bundle_dir)
            for slug, artifact in artifacts.items():
                download(artifact, bundles / slug)
            prepare_sites(bundles, stage)
        for folder in ("content", ".cache"):
            shutil.rmtree(stage / folder, ignore_errors=True)
        (stage / "revisions.json").write_text(json.dumps(revisions))
        # Both Nginx roots switch only after the whole site is ready.
        stage.chmod(0o755)
        next_site.unlink(missing_ok=True)
        next_site.symlink_to(stage.name)
        next_site.replace(current)
    finally:
        if current.resolve() != stage:
            shutil.rmtree(stage, ignore_errors=True)

    for old in SITE.glob("build-*"):
        if old != stage:
            shutil.rmtree(old, ignore_errors=True)
    print("Published docs and Storybooks", revisions)


if __name__ == "__main__":
    while True:
        try:
            if not (SITE / "current").is_symlink():
                refresh({})
            refresh(available_artifacts())
        except (OSError, ValueError, KeyError, RuntimeError, tarfile.TarError, subprocess.SubprocessError) as error:
            print(f"Site refresh failed: {error}")
        time.sleep(60)
