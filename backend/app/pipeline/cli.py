"""Debug CLI for running the DocIntel ingestion pipeline on a local file."""

import argparse
import json
import sys
from pathlib import Path

from app.pipeline.errors import PipelineError
from app.pipeline.router import parse_document


def main(argv: list[str] | None = None) -> int:
    """Parse a document from CLI arguments and print ParsedDocument JSON to stdout."""
    parser = argparse.ArgumentParser(
        prog="python -m app.pipeline.cli",
        description="Run the DocIntel ingestion pipeline and output ParsedDocument JSON.",
    )
    parser.add_argument("file", type=Path, help="Path to PDF, image, TIFF, XLSX, XLS, or CSV.")
    parser.add_argument(
        "--mime",
        dest="mime_hint",
        default=None,
        help="Optional MIME type hint (e.g. text/csv).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Bounded worker threads for multi-page PDF processing (default: 1).",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Print compact single-line JSON instead of indented JSON.",
    )
    args = parser.parse_args(argv)

    try:
        parsed = parse_document(
            args.file,
            mime_hint=args.mime_hint,
            max_workers=max(1, args.workers),
        )
    except PipelineError as exc:
        err_payload = {
            "error": {
                "code": exc.code,
                "message": exc.message,
                "details": exc.details,
            }
        }
        print(json.dumps(err_payload, indent=2), file=sys.stderr)
        return 1
    except FileNotFoundError as exc:
        err_payload = {"error": {"code": "FILE_NOT_FOUND", "message": str(exc), "details": None}}
        print(json.dumps(err_payload, indent=2), file=sys.stderr)
        return 1

    indent = None if args.compact else 2
    print(parsed.model_dump_json(indent=indent))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
