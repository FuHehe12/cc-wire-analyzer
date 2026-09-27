"""Generate frontend contracts from the same entry/registry used by HTTP help."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


def generated_contracts() -> dict[str, str]:
    results = {}
    for format_name, filename in (("json", "api.schema.json"), ("jsdoc", "api.types.js")):
        result = subprocess.run([sys.executable, "-B", str(ROOT / "src/main.py"),
                                 "schema", "--format", format_name],
                                cwd=ROOT, check=True, capture_output=True, encoding="utf-8", timeout=15)
        results[filename] = result.stdout.rstrip() + "\n"
    from jsonschema import Draft202012Validator
    Draft202012Validator.check_schema(json.loads(results["api.schema.json"]))
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "build/contracts")
    parser.add_argument("--check", action="store_true", help="Fail on missing or modified generated output")
    args = parser.parse_args(argv)
    generated = generated_contracts()
    if args.check:
        for filename, content in generated.items():
            target = args.output / filename
            if not target.is_file() or target.read_text(encoding="utf-8") != content:
                print(f"Contract output differs: {filename}", file=sys.stderr)
                return 1
    else:
        args.output.mkdir(parents=True, exist_ok=True)
        for filename, content in generated.items():
            (args.output / filename).write_text(content, encoding="utf-8", newline="\n")
    print("Registry contracts verified" if args.check else "Registry contracts generated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
