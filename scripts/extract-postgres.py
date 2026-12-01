"""Extract only the portable PostgreSQL runtime, with path confinement and ZIP CRC checks."""
import sys
from pathlib import Path
from zipfile import ZipFile

root = Path(__file__).resolve().parents[1] / "work" / "postgres"
root.mkdir(parents=True, exist_ok=True)
with ZipFile(sys.argv[1]) as archive:
    entries = [info for info in archive.infolist()
               if info.filename.startswith(("pgsql/bin/", "pgsql/lib/", "pgsql/share/"))]
    for info in entries:
        if not (root / info.filename).resolve().is_relative_to(root.resolve()):
            raise RuntimeError("Unsafe ZIP path")
        archive.extract(info, root)
print(f"Extracted {len(entries)} PostgreSQL runtime files; pgAdmin and installer excluded.")
