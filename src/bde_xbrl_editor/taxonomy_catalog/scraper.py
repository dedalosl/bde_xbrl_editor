"""Run the bundled BDE taxonomy catalog scraper."""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path


class TaxonomyCatalogScrapeError(Exception):
    """Raised when the BDE taxonomy scraper cannot complete."""


def bundled_scraper_root() -> Path:
    """Return the scraper source directory bundled inside this Python package."""
    return Path(__file__).resolve().parent / "bde_taxonomies_scraper"


def bundled_catalog_path() -> Path:
    """Return the catalog JSON shipped with the installed package."""
    return scraper_catalog_path(bundled_scraper_root())


def default_generated_catalog_path() -> Path:
    """Return the writable default path for catalogs generated at runtime."""
    return Path.home() / ".bde_xbrl_editor" / "taxonomies.json"


def default_runtime_scraper_root() -> Path:
    """Return the writable runtime copy used for bundled scraper dependencies."""
    return Path.home() / ".bde_xbrl_editor" / "bde_taxonomies_scraper"


def default_runtime_playwright_browsers_path() -> Path:
    """Return a stable, user-writable location for downloaded Playwright browsers."""
    return Path.home() / ".bde_xbrl_editor" / "playwright-browsers"


def _offline_scraper_candidates() -> tuple[Path, ...]:
    candidates: list[Path] = []
    env_path = os.environ.get("BDE_XBRL_OFFLINE_RUNTIME_DIR", "").strip()
    if env_path:
        root = Path(env_path).expanduser()
        candidates.extend((root / "bde_taxonomies_scraper", root))

    executable = Path(sys.executable).resolve()
    for parent in (executable.parent, *executable.parents):
        candidates.append(parent / "offline-runtime" / "bde_taxonomies_scraper")

    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        root = Path(bundle_root).resolve()
        candidates.append(root / "offline-runtime" / "bde_taxonomies_scraper")
        for parent in root.parents:
            candidates.append(parent / "offline-runtime" / "bde_taxonomies_scraper")

    return tuple(candidates)


def default_offline_scraper_root() -> Path | None:
    """Return a packaged offline scraper runtime, if one is available."""
    seen: set[Path] = set()
    for candidate in _offline_scraper_candidates():
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if (resolved / "package.json").is_file() and _node_dependencies_installed(resolved):
            return resolved
    return None


def default_scraper_root() -> Path:
    """Return the configured scraper project directory."""
    env_path = os.environ.get("BDE_TAXONOMIES_SCRAPER_ROOT", "").strip()
    if not env_path:
        env_path = os.environ.get("BDE_TAXONOMIES_CHECKER_ROOT", "").strip()
    if env_path:
        return Path(env_path).expanduser()
    offline_root = default_offline_scraper_root()
    if offline_root is not None:
        return offline_root
    return bundled_scraper_root()


def default_checker_root() -> Path:
    """Return the configured scraper root.

    Kept for compatibility with callers that used the previous external-checker
    name.
    """
    return default_scraper_root()


def _scraper_package_root(root: str | Path | None = None) -> Path:
    candidate = Path(root).expanduser() if root is not None else default_scraper_root()
    legacy_scraper = candidate / "scraper"
    if (legacy_scraper / "package.json").is_file():
        return legacy_scraper
    if (candidate / "package.json").is_file():
        return candidate
    return candidate


def scraper_catalog_path(root: str | Path | None = None) -> Path:
    scraper_root = _scraper_package_root(root)
    return scraper_root / "data" / "taxonomies.json"


def prepare_runtime_scraper(source_root: str | Path | None = None) -> Path:
    """Copy the bundled scraper into a writable runtime directory."""
    source = _scraper_package_root(source_root or bundled_scraper_root())
    runtime = default_runtime_scraper_root()
    runtime.mkdir(parents=True, exist_ok=True)

    for filename in (
        "package.json",
        "package-lock.json",
        "tsconfig.json",
        "playwright.config.ts",
    ):
        source_file = source / filename
        if source_file.is_file():
            shutil.copy2(source_file, runtime / filename)

    src_dest = runtime / "src"
    if src_dest.exists():
        shutil.rmtree(src_dest)
    shutil.copytree(source / "src", src_dest)

    data_source = source / "data"
    if data_source.is_dir():
        shutil.copytree(data_source, runtime / "data", dirs_exist_ok=True)

    return runtime


def _node_dependencies_installed(scraper_root: Path) -> bool:
    node_modules = scraper_root / "node_modules"
    bin_dir = node_modules / ".bin"
    return (
        (node_modules / "playwright").is_dir()
        and (node_modules / "ts-node" / "dist" / "bin.js").is_file()
        and ((bin_dir / "ts-node").exists() or (bin_dir / "ts-node.cmd").exists())
    )


def _node_executable(scraper_root: Path) -> str:
    env_path = os.environ.get("BDE_TAXONOMIES_NODE_BINARY", "").strip()
    if env_path:
        return str(Path(env_path).expanduser())

    for candidate in (
        scraper_root / "node" / "node.exe",
        scraper_root / "node" / "bin" / "node.exe",
        scraper_root / "node" / "bin" / "node",
        scraper_root / "node.exe",
        scraper_root / "node",
    ):
        if candidate.is_file():
            return str(candidate)
    return "node"


def _bundled_playwright_browsers_path(scraper_root: Path) -> Path | None:
    for candidate in (
        scraper_root / "playwright-browsers",
        scraper_root / "ms-playwright",
    ):
        if candidate.is_dir():
            return candidate
    return None


def _scraper_process_env(scraper_root: Path) -> dict[str, str]:
    env = os.environ.copy()
    browsers_path = _bundled_playwright_browsers_path(scraper_root)
    if browsers_path is not None:
        # An offline package must use the browser binaries shipped beside it,
        # even if the parent process has a different Playwright cache setting.
        env["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers_path)
    elif sys.platform == "win32":
        # On Windows, LOCALAPPDATA may be redirected to a per-session sandbox
        # path. Keep browser installs with the writable scraper runtime instead.
        env.setdefault(
            "PLAYWRIGHT_BROWSERS_PATH",
            str(default_runtime_playwright_browsers_path()),
        )

    node_path = Path(_node_executable(scraper_root))
    if node_path.is_file() and node_path.parent.is_dir():
        env["PATH"] = str(node_path.parent) + os.pathsep + env.get("PATH", "")
    return env


def _ensure_playwright_chromium(
    scraper_root: Path,
    *,
    env: dict[str, str],
    timeout_seconds: int,
    should_cancel: Callable[[], bool] | None,
) -> None:
    """Ensure the Chromium executable used by Playwright is available."""
    node = _node_executable(scraper_root)
    executable_script = "process.stdout.write(require('playwright').chromium.executablePath())"
    stdout, _ = _run_process(
        [node, "-e", executable_script],
        cwd=scraper_root,
        env=env,
        timeout_seconds=30,
        should_cancel=should_cancel,
        action="Comprobación de Chromium (Playwright)",
    )
    executable = Path(stdout.strip())
    if executable.is_file():
        return

    if _bundled_playwright_browsers_path(scraper_root) is not None:
        raise TaxonomyCatalogScrapeError(
            "Bundled Playwright Chromium is missing: "
            f"{executable}. Rebuild or reinstall the offline package."
        )

    playwright_cli = scraper_root / "node_modules" / "playwright" / "cli.js"
    if not playwright_cli.is_file():
        raise TaxonomyCatalogScrapeError(
            f"Playwright CLI was not found at {playwright_cli}; reinstall scraper dependencies"
        )
    _run_process(
        [node, str(playwright_cli), "install", "chromium"],
        cwd=scraper_root,
        env=env,
        timeout_seconds=timeout_seconds,
        should_cancel=should_cancel,
        action="Instalación de Chromium (Playwright)",
    )
    if not executable.is_file():
        raise TaxonomyCatalogScrapeError(
            "Playwright Chromium installation finished, but its executable "
            f"was not found at {executable}"
        )


def _npm_executable() -> str:
    """Return an npm launcher that ``subprocess`` can execute directly."""
    if os.name == "nt":
        npm_cmd = shutil.which("npm.cmd")
        if npm_cmd is not None:
            return npm_cmd
    return "npm"


def _scrape_command(scraper_root: Path) -> list[str]:
    ts_node_entry = scraper_root / "node_modules" / "ts-node" / "dist" / "bin.js"
    if _node_dependencies_installed(scraper_root) and ts_node_entry.is_file():
        return [str(_node_executable(scraper_root)), str(ts_node_entry), "src/index.ts"]
    return [_npm_executable(), "run", "scrape"]


def _process_diagnostics(stdout: str | bytes | None, stderr: str | bytes | None) -> str:
    sections = []
    for label, output in (("stderr", stderr), ("stdout", stdout)):
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        output = (output or "").strip()
        if len(output) > 4000:
            output = "… (inicio omitido)\n" + output[-4000:]
        if output:
            sections.append(f"{label}:\n{output}")
    return ("\n\n" + "\n\n".join(sections)) if sections else ""


def _stop_process(process: subprocess.Popen[str]) -> None:
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _run_process(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout_seconds: int,
    should_cancel: Callable[[], bool] | None,
    action: str,
) -> tuple[str, str]:
    program = Path(args[0]).name
    context = f"Ejecutable: {program}\nDirectorio del rastreador: {cwd}"
    started_at = time.monotonic()
    try:
        process = subprocess.Popen(
            args,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError as exc:
        hint = ""
        if program.lower() in {"node", "node.exe", "npm", "npm.cmd"}:
            hint = (
                "\nSi el paquete no incluye el rastreador completo, instala Node.js LTS con npm "
                "y vuelve a abrir la aplicación. Si lo incluye, extrae de nuevo todo el ZIP."
            )
        raise TaxonomyCatalogScrapeError(
            f"{action}: no se encontró {program}.\n{context}{hint}\n{exc}"
        ) from exc
    except OSError as exc:
        raise TaxonomyCatalogScrapeError(
            f"{action}: no se pudo iniciar el proceso.\n{context}\n{type(exc).__name__}: {exc}"
        ) from exc

    while True:
        if should_cancel is not None and should_cancel():
            _stop_process(process)
            raise TaxonomyCatalogScrapeError(f"{action} was cancelled")
        try:
            stdout, stderr = process.communicate(timeout=0.25)
            break
        except subprocess.TimeoutExpired as exc:
            if time.monotonic() - started_at > timeout_seconds:
                _stop_process(process)
                raise TaxonomyCatalogScrapeError(
                    f"{action}: tiempo de espera agotado ({timeout_seconds} s).\n{context}"
                    + _process_diagnostics(exc.stdout, exc.stderr)
                ) from None

    if process.returncode != 0:
        raise TaxonomyCatalogScrapeError(
            f"{action}: error (código de salida {process.returncode}).\n{context}"
            + _process_diagnostics(stdout, stderr)
        )
    return stdout, stderr


def _ensure_node_dependencies(
    scraper_root: Path,
    *,
    timeout_seconds: int,
    should_cancel: Callable[[], bool] | None,
) -> None:
    if _node_dependencies_installed(scraper_root):
        return

    command = (
        [_npm_executable(), "ci"]
        if (scraper_root / "package-lock.json").is_file()
        else [_npm_executable(), "install"]
    )
    install_env = _scraper_process_env(scraper_root)
    install_env["NODE_ENV"] = "development"
    install_env["npm_config_production"] = "false"
    _run_process(
        command,
        cwd=scraper_root,
        env=install_env,
        timeout_seconds=timeout_seconds,
        should_cancel=should_cancel,
        action="Instalación de dependencias del rastreador (npm)",
    )


def _runtime_scraper_root(root: str | Path | None) -> Path:
    scraper_root = _scraper_package_root(root)
    try:
        if scraper_root.resolve() == bundled_scraper_root().resolve():
            if _node_dependencies_installed(scraper_root):
                return scraper_root
            return prepare_runtime_scraper(scraper_root)
    except OSError:
        pass
    return scraper_root


def _refresh_reporting_content(
    scraper_root: Path,
    catalog_path: Path,
    env: dict[str, str],
    should_cancel: Callable[[], bool] | None,
) -> None:
    from .reporting_content import refresh_index, same_revision, save_index

    bundled = scraper_root / "data" / "reportingContent.json"
    script = scraper_root / "src" / "enrichReporting.ts"
    if not bundled.exists() or not script.exists():
        return
    index = json.loads(bundled.read_text(encoding="utf-8"))
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    local = catalog_path.with_suffix(".reporting-content.json")
    cached = dict(index)
    if local.is_file():
        try:
            previous = json.loads(local.read_text(encoding="utf-8"))
            if previous["entries"] == index["entries"]:
                documents = dict(index["documents"])
                for module in catalog["reportingModules"]:
                    for file in module["files"]:
                        url = file["url"]
                        evidence = previous["documents"].get(url)
                        if evidence and same_revision(file, evidence):
                            documents[url] = evidence
                cached["documents"] = documents
        except (ValueError, KeyError, TypeError, AttributeError):
            logging.getLogger(__name__).warning("Ignoring invalid reporting index %s", local)
    updated = refresh_index(catalog, cached, should_cancel=should_cancel, limit=45)
    if should_cancel and should_cancel():
        raise TaxonomyCatalogScrapeError("BDE scraper was cancelled")
    if updated == index:
        return
    save_index(local, updated)
    _run_process(
        [
            _node_executable(scraper_root),
            "node_modules/ts-node/dist/bin.js",
            "src/enrichReporting.ts",
            str(catalog_path.resolve()),
            str(local.resolve()),
        ],
        cwd=scraper_root,
        env=env,
        timeout_seconds=30,
        should_cancel=should_cancel,
        action="Asociación de documentos del BdE",
    )


def run_catalog_scrape(
    root: str | Path | None = None,
    *,
    output_path: str | Path | None = None,
    timeout_seconds: int = 900,
    setup_timeout_seconds: int = 900,
    should_cancel: Callable[[], bool] | None = None,
) -> Path:
    """Run the bundled scraper and return the generated taxonomies.json path."""
    scraper_root = _runtime_scraper_root(root)
    package_json = scraper_root / "package.json"
    if not package_json.is_file():
        raise TaxonomyCatalogScrapeError(
            f"BDE taxonomies scraper project not found at {scraper_root}"
        )
    catalog_output_path = (
        Path(output_path).expanduser()
        if output_path is not None
        else default_generated_catalog_path()
    )
    catalog_output_path.parent.mkdir(parents=True, exist_ok=True)
    _ensure_node_dependencies(
        scraper_root,
        timeout_seconds=setup_timeout_seconds,
        should_cancel=should_cancel,
    )

    env = _scraper_process_env(scraper_root)
    _ensure_playwright_chromium(
        scraper_root,
        env=env,
        timeout_seconds=setup_timeout_seconds,
        should_cancel=should_cancel,
    )
    env["BDE_TAXONOMIES_OUTPUT_PATH"] = str(catalog_output_path)
    _run_process(
        _scrape_command(scraper_root),
        cwd=scraper_root,
        env=env,
        timeout_seconds=timeout_seconds,
        should_cancel=should_cancel,
        action="Rastreo de la web del BdE",
    )

    if not catalog_output_path.is_file():
        raise TaxonomyCatalogScrapeError(
            f"BDE scraper finished but did not create {catalog_output_path}"
        )
    try:
        _refresh_reporting_content(scraper_root, catalog_output_path, env, should_cancel)
    except (OSError, ValueError, KeyError, TaxonomyCatalogScrapeError):
        if should_cancel and should_cancel():
            raise
        logging.getLogger(__name__).exception("Using the original catalog after indexing failed")
    return catalog_output_path


def setup_catalog_scraper(
    root: str | Path | None = None,
    *,
    setup_timeout_seconds: int = 900,
    should_cancel: Callable[[], bool] | None = None,
) -> Path:
    """Prepare the bundled scraper runtime and install its Node dependencies."""
    scraper_root = _runtime_scraper_root(root)
    package_json = scraper_root / "package.json"
    if not package_json.is_file():
        raise TaxonomyCatalogScrapeError(
            f"BDE taxonomies scraper project not found at {scraper_root}"
        )
    _ensure_node_dependencies(
        scraper_root,
        timeout_seconds=setup_timeout_seconds,
        should_cancel=should_cancel,
    )
    _ensure_playwright_chromium(
        scraper_root,
        env=_scraper_process_env(scraper_root),
        timeout_seconds=setup_timeout_seconds,
        should_cancel=should_cancel,
    )
    return scraper_root


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the BDE taxonomy catalog scraper.")
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Scraper package directory. Defaults to the bundled scraper.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Path for generated taxonomies.json. Defaults to ~/.bde_xbrl_editor/taxonomies.json.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=900,
        help="Maximum scrape time in seconds.",
    )
    parser.add_argument(
        "--setup-timeout",
        type=int,
        default=900,
        help="Maximum dependency setup time in seconds.",
    )
    parser.add_argument(
        "--setup-only",
        action="store_true",
        help="Install scraper dependencies without running a catalog scrape.",
    )
    args = parser.parse_args(argv)
    try:
        if args.setup_only:
            path = setup_catalog_scraper(
                args.root,
                setup_timeout_seconds=args.setup_timeout,
            )
        else:
            path = run_catalog_scrape(
                args.root,
                output_path=args.output,
                timeout_seconds=args.timeout,
                setup_timeout_seconds=args.setup_timeout,
            )
    except TaxonomyCatalogScrapeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
