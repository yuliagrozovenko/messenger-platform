"""Export or check the default public schema without loading local credentials."""
import argparse
import json
import sys

if __package__:
    from .local import MODULE_DIRS, ROOT
else:
    from local import MODULE_DIRS, ROOT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail on schema drift without writing the file")
    args = parser.parse_args()
    sys.path[:0] = [str(ROOT / directory) for directory in MODULE_DIRS]
    from messenger_platform_api.config import Settings
    from messenger_platform_api.main import create_app

    # Keep opt-in development routes out of the public contract even in a configured shell.
    settings = Settings(database_url="postgresql+asyncpg://messenger_runtime@127.0.0.1:55432/messenger_platform")
    schema = create_app(settings).openapi()
    destination = ROOT / "docs" / "openapi.json"
    if args.check:
        if not destination.is_file() or json.loads(destination.read_text(encoding="utf-8")) != schema:
            raise SystemExit("OpenAPI changed. Review the API and run python scripts/export_openapi.py")
        print("Public OpenAPI is up to date")
        return
    destination.write_text(json.dumps(schema, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print("Public OpenAPI written to docs/openapi.json")


if __name__ == "__main__":
    main()
