"""Shared survey checkpoints and the deduplicated mosque catalog."""
import os
from uuid import uuid4

from bson import ObjectId
from pymongo import MongoClient, ReadPreference, ReturnDocument, UpdateOne
from pymongo.errors import DuplicateKeyError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from .places import NEARBY, normalize, now

LEASE_SECONDS = 90
ACTIVE = ("running", "pausing", "stopping")
INTERRUPTED = {"pausing": "paused", "stopping": "stopped"}


class ConfigurationError(Exception):
    pass


class LeaseLost(Exception):
    pass


def lease_active():
    return {"$gt": [{"$ifNull": ["$lease_until", "$$NOW"]}, "$$NOW"]}


def lease_deadline(seconds):
    return {"$dateAdd": {"startDate": "$$NOW", "unit": "second", "amount": seconds}}


class MongoStore:
    def __init__(self, database, lease_seconds=LEASE_SECONDS):
        self.database = database
        self.lease_seconds = lease_seconds
        self.workspaces = {mode: Workspace(self, mode) for mode in ("google", "demo")}

    @classmethod
    def connect(cls):
        uri = os.environ.get("GEOSCRAPER_MONGODB_URI", "").strip()
        name = os.environ.get("GEOSCRAPER_MONGODB_DATABASE", "geoscraper").strip()
        if not uri or not name:
            raise ConfigurationError("Configure MongoDB in .env using .env.example.")
        client = MongoClient(uri, serverSelectionTimeoutMS=5000, timeoutMS=12000, tz_aware=True)
        try:
            database = client.get_database(name, read_preference=ReadPreference.PRIMARY,
                                           write_concern=WriteConcern("majority"))
            hello = database.command("hello")
            if not hello.get("setName") and hello.get("msg") != "isdbgrid":
                raise ConfigurationError("GeoScraper requires MongoDB Atlas or a MongoDB replica set.")
            store = cls(database)
            store.initialize()
            return store
        except Exception:
            client.close()
            raise

    def initialize(self):
        for workspace in self.workspaces.values():
            workspace.initialize()

    def close(self):
        self.database.client.close()

    def for_job(self, job_id):
        return self.workspaces["demo" if job_id.startswith("demo-") else "google"]

    def list_jobs(self):
        return sorted(
            (job for workspace in self.workspaces.values() for job in workspace.list_jobs()),
            key=lambda job: (job["created"], job["id"]), reverse=True,
        )

    def transaction(self, callback):
        with self.database.client.start_session() as session:
            return session.with_transaction(
                callback, read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"),
                read_preference=ReadPreference.PRIMARY,
            )


class Workspace:
    def __init__(self, store, mode):
        self.store = store
        self.mode = mode
        self.prefix = "demo-" if mode == "demo" else ""
        prefix = "demo_" if self.prefix else ""
        self.jobs = store.database[prefix + "surveys"]
        self.places = store.database[prefix + "places"]
        self.links = store.database[prefix + "survey_places"]
        self.archive = store.database[prefix + "sqlite_places"]
        self.metadata = store.database["metadata"]

    def initialize(self):
        self.places.create_index("source_ids", unique=True, partialFilterExpression={"source_ids.0": {"$exists": True}})
        self.places.create_index([("normalized", 1), ("latitude", 1), ("longitude", 1)])
        self.places.create_index([("review_status", 1), ("_id", 1)])
        self.links.create_index([("job_id", 1), ("place_id", 1)], unique=True)
        self.links.create_index([("job_id", 1), ("_id", 1)])
        self.archive.create_index("job_id")
        try:
            self.metadata.update_one({"_id": self.mode}, {"$setOnInsert": {"catalog_revision": 0}}, upsert=True)
        except DuplicateKeyError:
            # Another instance initialized this workspace at the same time.
            pass

    def create_job(self, settings, tasks):
        job_id = self.prefix + uuid4().hex
        self.jobs.insert_one({
            **settings, "_id": job_id, "created": now(), "status": "paused", "message": "",
            "duplicates": 0, "outside": 0, "filtered": 0, "total": len(tasks),
            "completed": 0, "tasks": tasks,
        })
        return self.get_job(job_id)

    def _job_views(self, match):
        visible_links = self._visible_places()
        return self.jobs.aggregate([
            {"$match": {**match, "status": {"$ne": "importing"}}},
            {"$project": {"tasks": 0, "lease_token": 0, "current_task": 0, "legacy": 0}},
            {"$set": {"lease_active": lease_active()}},
            {"$lookup": {
                "from": self.links.name, "localField": "_id", "foreignField": "job_id",
                "pipeline": [*visible_links, {"$count": "count"}], "as": "results",
            }},
        ])

    @staticmethod
    def _job_view(document):
        job = dict(document)
        job["id"] = job.pop("_id")
        job["collected"] = (job.pop("results") or [{"count": 0}])[0]["count"]
        alive = job.pop("lease_active")
        job.pop("lease_until", None)
        if job["status"] in ACTIVE and not alive:
            job["status"] = INTERRUPTED.get(job["status"], "paused")
            job["message"] = "Worker lease expired. Resume to continue from the last completed search."
        return job

    def get_job(self, job_id):
        with self._job_views({"_id": job_id}) as cursor:
            document = next(cursor, None)
        return self._job_view(document) if document else None

    def list_jobs(self):
        return [self._job_view(job) for job in self._job_views({})]

    def start(self, job_id, token):
        return self.jobs.find_one_and_update(
            {"_id": job_id, "$or": [
                {"status": {"$in": ["paused", "stopped", "error"]}},
                {"status": {"$in": ACTIVE}, "$expr": {"$not": [lease_active()]}},
            ]},
            [
                {"$set": {
                    "status": "running", "message": "Starting survey…", "lease_token": token,
                    "lease_until": lease_deadline(self.store.lease_seconds),
                }},
                {"$unset": "current_task"},
            ],
            return_document=ReturnDocument.AFTER,
        )

    def owned(self, job_id, token, **fields):
        return {"_id": job_id, "lease_token": token, "$expr": lease_active(), **fields}

    def request_stop(self, job_id, state):
        return bool(self.jobs.update_one(
            {"_id": job_id, "status": "running", "$expr": lease_active()},
            {"$set": {"status": state, "message": "Waiting for the worker to save progress…"}},
        ).matched_count)

    def worker_state(self, job_id, token, renew=False):
        match = self.owned(job_id, token)
        if renew:
            job = self.jobs.find_one_and_update(
                {**match, "status": "running"},
                [{"$set": {"lease_until": lease_deadline(self.store.lease_seconds)}}],
                projection={"status": 1},
            )
            if job:
                return job["status"]
        job = self.jobs.find_one(match, {"status": 1})
        if not job:
            raise LeaseLost
        return job["status"]

    def claim(self, job_id, token, task_index, task):
        match = self.owned(job_id, token, status="running", current_task={"$exists": False})
        match[f"tasks.{task_index}.done"] = False
        result = self.jobs.update_one(match, {"$set": {
            "current_task": task_index,
            "message": f'Searching {task["keyword"]} near {task["lat"]:.5f}, {task["lng"]:.5f}',
        }})
        if not result.matched_count:
            raise LeaseLost

    def finish(self, job_id, token, state, message):
        # A pause or stop can arrive between the last control check and finishing.
        status = {"$switch": {"branches": [
            {"case": {"$eq": ["$status", old]}, "then": new} for old, new in INTERRUPTED.items()
        ], "default": state}}
        self.jobs.update_one(
            self.owned(job_id, token),
            [
                {"$set": {
                    "status": status,
                    "message": {"$cond": [
                        {"$in": ["$status", list(INTERRUPTED)]}, "Progress saved.", {"$literal": message},
                    ]},
                }},
                {"$unset": ["current_task", "lease_token", "lease_until"]},
            ],
        )

    def complete(self, job_id, token, task_index, results, counts):
        match = self.owned(job_id, token, status="running", current_task=task_index)

        def commit(session):
            if not self.jobs.find_one(match, {"_id": 1}, session=session):
                raise LeaseLost
            duplicates = self.record_places(job_id, results, session)
            result = self.jobs.update_one(match, {
                "$set": {f"tasks.{task_index}.done": True},
                "$unset": {"current_task": ""},
                "$inc": {**counts, "duplicates": duplicates, "completed": 1},
            }, session=session)
            if not result.matched_count:
                raise LeaseLost

        self.store.transaction(commit)

    def record_places(self, job_id, results, session):
        if not results:
            return 0
        # Take the workspace write lock before reading candidates. Transactions that
        # race on a nearby name or source ID will retry against the committed catalog.
        self.metadata.update_one({"_id": self.mode}, {"$inc": {"catalog_revision": 1}}, session=session)
        normalized = [normalize(row["name"]) for row in results]
        source_ids = sorted({row["source_id"] for row in results if row["source_id"]})
        nearby = [
            {"normalized": name, **{
                key: {"$gt": row[key] - NEARBY, "$lt": row[key] + NEARBY}
                for key in ("latitude", "longitude")
            }}
            for row, name in zip(results, normalized)
        ]
        clauses = nearby
        if source_ids:
            clauses = [{"source_ids": {"$in": source_ids}, "source_ids.0": {"$exists": True}}, *nearby]
        candidates = list(self.places.find({"$or": clauses}, session=session).sort("_id"))
        by_source = {source: place for place in candidates for source in place["source_ids"]}
        by_name = {}
        for place in candidates:
            by_name.setdefault(place["normalized"], []).append(place)

        new_places, aliases, linked = {}, {}, {}
        duplicates = 0
        for row, name in zip(results, normalized):
            source = row["source_id"]
            place = by_source.get(source) or next((
                candidate for candidate in by_name.get(name, [])
                if all(abs(candidate[key] - row[key]) < NEARBY for key in ("latitude", "longitude"))
            ), None)
            if place is None:
                place = {
                    **row, "_id": ObjectId(), "normalized": name,
                    "source_ids": [source] if source else [], "review_status": "pending", "reviewed_at": "",
                }
                new_places[place["_id"]] = place
                by_name.setdefault(name, []).append(place)
            else:
                duplicates += 1
                if source and source not in place["source_ids"]:
                    place["source_ids"].append(source)
                    if place["_id"] not in new_places:
                        aliases.setdefault(place["_id"], []).append(source)
            if source:
                by_source[source] = place
            linked[place["_id"]] = None

        if new_places:
            self.places.insert_many(list(new_places.values()), session=session)
        if aliases:
            self.places.bulk_write([
                UpdateOne({"_id": place_id}, {"$addToSet": {"source_ids": {"$each": sources}}})
                for place_id, sources in aliases.items()
            ], session=session)
        self.links.bulk_write([
            UpdateOne({"job_id": job_id, "place_id": place_id}, {"$setOnInsert": {"job_id": job_id, "place_id": place_id}},
                      upsert=True)
            for place_id in linked
        ], session=session)
        return duplicates

    def _visible_places(self):
        return [
            {"$lookup": {
                "from": self.places.name, "localField": "place_id", "foreignField": "_id",
                "pipeline": [{"$match": {"review_status": {"$ne": "deleted"}}}], "as": "place",
            }},
            {"$unwind": "$place"},
        ]

    def survey_places(self, job_id, offset=None, limit=None):
        pipeline = [{"$match": {"job_id": job_id}}, {"$sort": {"_id": 1}}, *self._visible_places(),
                    {"$replaceWith": "$place"}]
        if offset is None:
            return self.links.aggregate(pipeline)
        with self.links.aggregate([
            *pipeline,
            {"$facet": {"items": [{"$skip": offset}, {"$limit": limit}], "total": [{"$count": "count"}]}},
        ]) as cursor:
            result = next(cursor)
        return {
            "items": [self.place_view(place) for place in result["items"]],
            "total": (result["total"] or [{"count": 0}])[0]["count"],
        }

    @staticmethod
    def place_view(place):
        return {key: place[key] for key in (
            "name", "latitude", "longitude", "address", "phone", "rating", "url", "source_id",
            "created", "category", "review_status", "reviewed_at",
        )} | {"id": str(place["_id"])}

    def review(self, job_id, place_id, state):
        if not ObjectId.is_valid(place_id):
            return False
        place_id = ObjectId(place_id)
        if not self.links.find_one({"job_id": job_id, "place_id": place_id}, {"_id": 1}):
            return False
        return bool(self.places.update_one(
            {"_id": place_id, "review_status": {"$ne": "deleted"}},
            {"$set": {"review_status": state, "reviewed_at": now() if state != "pending" else ""}},
        ).matched_count)

    def verified(self):
        return self.places.find({"review_status": "verified"}).sort("_id")
