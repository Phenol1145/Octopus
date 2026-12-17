"""Pack the monitor, its local dependencies and its UI into a relocatable Python zipapp."""
from pathlib import Path
import argparse
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MODULES = (
    "__init__", "chatgpt", "monitor_snapshot", "job_metrics", "jobs", "models", "cost",
    "registry", "transport", "ssh_parser", "training", "compute_read", "compute_write", "colab_transport",
)


def build(target: Path) -> None:
    html = ROOT / "ui/dist/chatgpt.html"
    if not html.is_file():
        raise SystemExit("Build the UI first with npm run build --prefix ui")
    target.parent.mkdir(exist_ok=True, parents=True)
    with zipfile.ZipFile(target, mode="x", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("__main__.py", "from octopus.chatgpt import main\nmain()\n")
        for module in MODULES:
            source = ROOT / f"octopus/{module}.py"
            archive.write(source, source.relative_to(ROOT))
        archive.write(html, "octopus/chatgpt.html")
        archive.write(ROOT / "LICENSE", "LICENSE")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    build(parser.parse_args().output)
