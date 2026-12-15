"""Check the packaged dump reader against independent catalog projections."""

import argparse
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
from database_schema import MEMBER
from verify_resource_app import CATALOG, ISOLATED_PYTHON, build_release, check


REFERENCE = CATALOG.parent / "database-ddl-reference"


def catalog_summary():
    result = {}
    with (CATALOG.parent / "database-tables.tsv").open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream, delimiter="\t")
        next(rows)
        for database, table, _, _, primary, columns in rows:
            result[(database, table)] = (columns.split(" | "), primary.split(" | ") if primary else [])
    return result


def verify_recovery_reference(report):
    reference = json.loads((REFERENCE / "reference.json").read_bytes())
    archive_input = reference["archive_input"]
    check(report["source"] == {"path": archive_input["member"], **archive_input["gzip"]},
          "compressed database member fingerprint")
    inventory = reference["inventory"]
    raw = (REFERENCE / inventory["path"]).read_bytes()
    check(len(raw) == inventory["size_bytes"] and sha256(raw).hexdigest() == inventory["sha256"],
          "DDL projection fingerprint")
    actual = {(row["database"], row["table"]): row for row in report["tables"]}
    candidates = list(csv.DictReader(io.StringIO(raw.decode("ascii")), delimiter="\t"))
    check(set(actual) == {(row["schema"], row["table"]) for row in candidates}, "DDL projection identity")
    for row in candidates:
        name = row["schema"], row["table"]
        parsed = actual[name]
        counts = {kind: sum(index["kind"] == kind for index in parsed["indexes"]) for kind in ("primary", "index", "unique")}
        check((parsed["line"], len(parsed["columns"]), counts["primary"], counts["index"], counts["unique"],
               len(parsed["foreign_keys"]), parsed["engine"], parsed["charset"])
              == (int(row["archive_ddl_line"]), int(row["columns"]), int(row["primary_keys"]),
                  int(row["secondary_keys"]), int(row["unique_keys"]), int(row["foreign_keys"]),
                  row["engine"] or None, row["charset"] or None), f"{name}: archive table structure")
    return reference["comparison"]["same_create_table_count_ignoring_table_auto_increment"]


def verify(archive):
    with TemporaryDirectory(prefix="database-schema-reader-") as name:
        root = Path(name)
        fixture, release = root / "data.tar.gz", root / "database-schema.pyz"
        with tarfile.open(archive, "r|gz") as src, tarfile.open(fixture, "w:gz") as dst:
            for member in src:
                if member.name == MEMBER:
                    check(member.isfile(), "database source is not a regular archive member")
                    copied = tarfile.TarInfo(MEMBER)
                    copied.size = member.size
                    with src.extractfile(member) as content:
                        dst.addfile(copied, content)
        release_info = build_release(release, root / "repeat.pyz")
        command = [*ISOLATED_PYTHON, "-X", "utf8", release.name, fixture.name, "database-schema"]
        report = json.loads(subprocess.check_output(command, cwd=root, timeout=120))
        single = json.loads(subprocess.check_output([*command, "--database", "xunxian_ims_84", "--table", "malay_playerinfo"],
                                                   cwd=root, timeout=120))
        absent = subprocess.run([*command, "--table", "absent_schema_fixture"], cwd=root, capture_output=True, timeout=120)
        check(absent.returncode == 1 and json.loads(absent.stdout)["tables"] == [], "unmatched filter result")
    actual = {}
    columns = indexes = keys = 0
    for table in report["tables"]:
        key = table["database"], table["table"]
        check(key not in actual, "repeated table metadata")
        names = [column["name"] for column in table["columns"]]
        primary = [part["column"] for index in table["indexes"] if index["kind"] == "primary" for part in index["columns"]]
        actual[key] = names, primary
        columns += len(names)
        indexes += len(table["indexes"])
        keys += len(table["foreign_keys"])
    check(actual == catalog_summary() and len(actual) == report["table_count"] == 419,
          "tables, ordered columns or primary keys differ from the historical catalog")
    check((columns, indexes, keys) == (2789, 764, 8), "archive DDL structural counts")
    normalized_match = verify_recovery_reference(report)
    expected = [item for item in report["tables"] if (item["database"], item["table"]) == ("xunxian_ims_84", "malay_playerinfo")]
    check(single["tables"] == expected and single["source"] == report["source"], "single table query differs")
    check(any(column["name"] == "account" for column in expected[0]["columns"])
          and {("xunxian_84", name) for name in ("dbi_socket", "lock_characters")} <= actual.keys(),
          "archive definitions for database proxy and restore consumers")
    return {"passed": True, "release": release_info, "source": report["source"], "databases": report["database_counts"],
            "tables": len(actual), "columns": columns, "indexes": indexes, "foreign_keys": keys,
            "matching_ddl_ignoring_table_counters": normalized_match}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(verify(parser.parse_args().archive), indent=2))
