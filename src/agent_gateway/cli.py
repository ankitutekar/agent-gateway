"""Command line: ``agent-gateway validate ...`` and ``agent-gateway contracts export``.

Exit codes: 0 valid (warnings may be printed), 1 invalid or stale, 2 bad command line.
"""

import argparse
import sys
from pathlib import Path

from agent_gateway.contracts import (
    ContractError,
    grant_exceeds_request,
    load_manifest,
    load_registry,
)
from agent_gateway.contracts.schemas import export, stale_files
from agent_gateway.settings import MissingAPIKeyError, Settings

DEFAULT_SCHEMA_DIR = Path("contracts/v0")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agent-gateway")
    commands = parser.add_subparsers(dest="command", required=True)

    validate = commands.add_parser("validate", help="check manifest or registry files")
    what = validate.add_subparsers(dest="what", required=True)
    manifest = what.add_parser("manifest", help="check agent manifests (agent.yaml)")
    manifest.add_argument("files", nargs="+", type=Path)
    registry = what.add_parser("registry", help="check a registry (agents.yaml)")
    registry.add_argument("file", type=Path)
    registry.add_argument(
        "--manifest",
        dest="manifests",
        action="append",
        type=Path,
        default=[],
        help="also compare each grant with this manifest (repeatable)",
    )

    serve = commands.add_parser("serve", help="run the gateway")
    # Loopback by default: on a laptop, listening on every interface would expose the
    # gateway (and the key it adds) to the local network. Docker sets 0.0.0.0 explicitly.
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8080)

    contracts = commands.add_parser("contracts", help="manage the JSON Schema files")
    action = contracts.add_subparsers(dest="action", required=True)
    exporter = action.add_parser("export", help="regenerate the schema files from the models")
    exporter.add_argument("--dir", type=Path, default=DEFAULT_SCHEMA_DIR)
    exporter.add_argument("--check", action="store_true", help="only report stale files")
    return parser


def _report(error: ContractError) -> None:
    print(f"INVALID {error.path}", file=sys.stderr)
    for problem in error.problems:
        print(f"  - {problem}", file=sys.stderr)


def _validate_manifests(files: list[Path]) -> int:
    status = 0
    for path in files:
        try:
            manifest = load_manifest(path)
        except ContractError as exc:
            _report(exc)
            status = 1
        else:
            print(f"OK {path} ({manifest.agent_id})")
    return status


def _validate_registry(file: Path, manifest_files: list[Path]) -> int:
    try:
        registry = load_registry(file)
        manifests = [load_manifest(path) for path in manifest_files]
    except ContractError as exc:
        _report(exc)
        return 1
    print(f"OK {file} (agents: {len(registry.agents)})")

    entries = {entry.agent_id: entry for entry in registry.agents}
    for manifest in manifests:
        entry = entries.get(manifest.agent_id)
        if entry is None:
            print(f"WARN {manifest.agent_id}: has a manifest but no registry entry (no access)")
            continue
        for finding in grant_exceeds_request(manifest, entry):
            print(f"WARN {manifest.agent_id}: {finding}")
    compared = {m.agent_id for m in manifests}
    for agent_id in entries.keys() - compared:
        print(f"NOTE {agent_id}: no manifest given, grant not compared")
    return 0


def _export(folder: Path, check: bool) -> int:
    if check:
        stale = stale_files(folder)
        for name in stale:
            print(f"STALE {folder / name}: run `agent-gateway contracts export`", file=sys.stderr)
        return 1 if stale else 0
    for name in export(folder):
        print(f"WROTE {folder / name}")
    return 0


def _serve(host: str, port: int) -> int:
    import uvicorn  # imported here: only this command needs the server

    from agent_gateway.app import create_app
    from agent_gateway.tracing import OtelObserver, provider_from_env

    try:
        settings = Settings.from_env()
    except MissingAPIKeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    provider = provider_from_env()
    if provider is None:
        print("note: OTEL_EXPORTER_OTLP_ENDPOINT not set; running without tracing", file=sys.stderr)
    observer = OtelObserver(provider) if provider else None
    try:
        uvicorn.run(create_app(settings, observer=observer), host=host, port=port)
    finally:
        if provider:
            provider.shutdown()  # send any spans still waiting in the batch
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "serve":
        return _serve(args.host, args.port)
    if args.command == "validate" and args.what == "manifest":
        return _validate_manifests(args.files)
    if args.command == "validate":
        return _validate_registry(args.file, args.manifests)
    return _export(args.dir, args.check)


if __name__ == "__main__":
    sys.exit(main())
