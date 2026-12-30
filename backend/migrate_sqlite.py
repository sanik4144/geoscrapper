"""Read an old GeoScraper SQLite snapshot and copy it to MongoDB on request."""
import argparse
import hashlib
import json
import shutil
import sqlite3
import tempfile
from contextlib import closing
from itertools import groupby
from pathlib import Path

from pymongo import UpdateOne
from pymongo.errors import PyMongoError

from .config import data_directory, load_config
from .places import FIELDS
from .storage import ConfigurationError, MongoStore

TABLES = ("jobs", "queries", "places")
BATCH = 100


def file_version(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_ino, info.st_size, info.st_mtime_ns


def read_snapshot(path):
    # SQLite can initialize WAL sidecars even for a read-only connection. Open a
    # temporary copy so the source directory never receives SQLite writes.
    path = path.resolve()
    wal = path.with_name(path.name + "-wal")
    version = file_version(path), file_version(wal)
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / path.name
        shutil.copyfile(path, target)
        if version[1] and version[1][1]:
            shutil.copyfile(wal, target.with_name(target.name + "-wal"))
        if (file_version(path), file_version(wal)) != version:
            raise ValueError("SQLite changed during the copy. Close the old app and try again.")
        snapshot = read_copy(target)
    return snapshot


def read_copy(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as copy:
        if copy.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("SQLite integrity check failed.")
        if copy.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("SQLite contains broken survey references.")
        copy.row_factory = sqlite3.Row
        snapshot = {
            table: [dict(row) for row in copy.execute(f"SELECT * FROM {table} ORDER BY id")]
            for table in TABLES
        }
    ids = {job["id"] for job in snapshot["jobs"]}
    if any(row["job_id"] not in ids for table in ("queries", "places") for row in snapshot[table]):
        raise ValueError("SQLite contains searches or places without a survey.")
    for job in snapshot["jobs"]:
        if job["mode"] not in {"google", "demo"}:
            raise ValueError("SQLite contains an unknown survey source.")
        json.loads(job["polygon"])
        json.loads(job["keywords"])
    return snapshot


def snapshot_id(snapshot):
    contents = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(contents).hexdigest()


def group_by_job(rows):
    return {job_id: list(group) for job_id, group in groupby(sorted(rows, key=lambda row: row["job_id"]),
                                                            key=lambda row: row["job_id"])}


def import_places(workspace, job_id, rows):
    archive = {f'{job_id}:{row["id"]}': row for row in rows}

    def commit(session):
        existing = {doc["_id"] for doc in workspace.archive.find(
            {"_id": {"$in": list(archive)}}, {"_id": 1}, session=session
        )}
        pending = {key: row for key, row in archive.items() if key not in existing}
        if not pending:
            return
        workspace.record_places(job_id, [
            {**{field: row[field] if row[field] is not None else "" for field in FIELDS}, "category": ""}
            for row in pending.values()
        ], session)
        workspace.archive.bulk_write([
            UpdateOne({"_id": key}, {"$setOnInsert": {"job_id": job_id, "sqlite_row": row}}, upsert=True)
            for key, row in pending.items()
        ], session=session)

    workspace.store.transaction(commit)


def migrate(snapshot, store):
    fingerprint = snapshot_id(snapshot)
    searches = group_by_job(snapshot["queries"])
    results = group_by_job(snapshot["places"])
    for legacy in snapshot["jobs"]:
        old_id = legacy["id"]
        workspace = store.workspaces[legacy["mode"]]
        job_id = f"{workspace.prefix}sqlite-{fingerprint}-{old_id}"
        tasks = [
            {"lat": row["lat"], "lng": row["lng"], "keyword": row["keyword"],
             "done": bool(row["done"]), "sqlite_query_id": row["id"]}
            for row in searches.get(old_id, [])
        ]
        state, message = legacy["status"], legacy["message"]
        if state in {"running", "pausing", "stopping"}:
            state, message = "paused", "Imported from SQLite. Resume to continue from saved searches."
        job = {
            **{key: legacy[key] for key in ("name", "size", "mode", "created", "duplicates", "outside")},
            "polygon": json.loads(legacy["polygon"]), "keywords": json.loads(legacy["keywords"]),
            "tasks": tasks, "total": len(tasks), "completed": sum(task["done"] for task in tasks),
            "filtered": 0, "status": "importing", "message": "", "legacy": legacy,
        }
        workspace.jobs.update_one({"_id": job_id}, {"$setOnInsert": job}, upsert=True)
        rows = results.get(old_id, [])
        for offset in range(0, len(rows), BATCH):
            import_places(workspace, job_id, rows[offset:offset + BATCH])
        if workspace.archive.count_documents({"job_id": job_id}) != len(rows):
            raise RuntimeError("An imported survey did not pass the original row count check.")
        workspace.jobs.update_one({"_id": job_id, "status": "importing"},
                                  {"$set": {"status": state, "message": message or ""}})


def main():
    load_config()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sqlite_file", nargs="?", type=Path, default=data_directory() / "geoscraper.sqlite")
    parser.add_argument("--apply", action="store_true", help="Connect to configured MongoDB and copy data.")
    args = parser.parse_args()
    try:
        snapshot = read_snapshot(args.sqlite_file)
    except (OSError, sqlite3.Error, ValueError, KeyError):
        parser.exit(1, "Unable to read a valid GeoScraper SQLite snapshot. Close the old app and check the file.\n")
    print(f"SQLite snapshot {snapshot_id(snapshot)}")
    for mode in ("google", "demo"):
        ids = {row["id"] for row in snapshot["jobs"] if row["mode"] == mode}
        queries = [row for row in snapshot["queries"] if row["job_id"] in ids]
        places = sum(row["job_id"] in ids for row in snapshot["places"])
        print(f"{mode}: {len(ids)} surveys, {len(queries)} searches ({sum(bool(q['done']) for q in queries)} complete), {places} original place rows")
    if not args.apply:
        print("Dry run complete. The source was read without writes. Use --apply when ready to import.")
        return
    try:
        store = MongoStore.connect()
        try:
            migrate(snapshot, store)
        finally:
            store.close()
    except ConfigurationError as error:
        parser.exit(1, f"{error}\n")
    except (PyMongoError, ValueError, RuntimeError):
        parser.exit(1, "Import could not finish. Check MongoDB configuration and retry using the same SQLite snapshot.\n")
    print("Import complete. Original place rows and search checkpoints were checked and preserved.")


if __name__ == "__main__":
    main()
