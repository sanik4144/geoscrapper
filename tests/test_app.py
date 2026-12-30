import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi.testclient import TestClient
from pymongo import MongoClient
from pymongo.write_concern import WriteConcern

from backend.collector import CollectionPaused, GoogleCollector, Place, sample
from backend.geo import contains, grid, parse_place, place_key
from backend.main import create_app
from backend.migrate_sqlite import migrate, read_snapshot
from backend.places import prepare_results
from backend.storage import LeaseLost, MongoStore

POLYGON = [[24, 90], [24, 90.002], [24.002, 90.002], [24.002, 90]]
PAYLOAD = {"name": "Synthetic test", "polygon": POLYGON, "size": 500, "keywords": ["mosque", "masjid"]}
TEST_URI = os.environ.get("GEOSCRAPER_TEST_MONGODB_URI")


def result(source="fixture:1", name="Fixture mosque", lat=24.001, lng=90.001, category="Mosque"):
    return Place(name, lat, lng, phone="+0000", source_id=source, category=category)


def fixture_sqlite(path):
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.executescript("""
        CREATE TABLE jobs(id INTEGER PRIMARY KEY, name TEXT, polygon TEXT, size INTEGER, keywords TEXT,
            mode TEXT, status TEXT, created TEXT, message TEXT, duplicates INTEGER, outside INTEGER);
        CREATE TABLE queries(id INTEGER PRIMARY KEY, job_id INTEGER REFERENCES jobs(id),
            lat REAL, lng REAL, keyword TEXT, done INTEGER);
        CREATE TABLE places(id INTEGER PRIMARY KEY, job_id INTEGER REFERENCES jobs(id), name TEXT,
            normalized TEXT, latitude REAL, longitude REAL, url TEXT, address TEXT, phone TEXT,
            rating TEXT, source_id TEXT, created TEXT);
    """)
    for job_id, mode in enumerate(("google", "google", "demo"), 1):
        connection.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
            job_id, f"Legacy {job_id}", json.dumps(POLYGON), 500, '["mosque","masjid"]', mode,
            "running" if job_id == 1 else "completed", "2025-01-01T00:00:00Z", "", 4, 1,
        ))
        connection.execute("INSERT INTO queries VALUES (?,?,?,?,?,?)", (job_id, job_id, 24.001, 90.001, "mosque", 1))
        connection.execute("INSERT INTO places VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
            job_id, job_id, "Fixture mosque", "fixture mosque", 24.001, 90.001, "",
            "Original address " + str(job_id), "", "", "fixture:1", "2025-01-01T00:00:00Z",
        ))
    connection.execute("INSERT INTO queries VALUES (4,1,24.001,90.001,'masjid',0)")
    connection.commit()
    return connection


class GeometryTests(unittest.TestCase):
    def test_grid_and_polygon(self):
        poly = [(24, 90), (24, 90.008), (24.008, 90.008), (24.008, 90)]
        points = grid(poly, 500)
        self.assertEqual(len(points), 4)
        self.assertTrue(all(contains(p, poly) for p in points))
        self.assertTrue(contains((24, 90), poly))
        self.assertFalse(contains((24.02, 90), poly))

    def test_place_only(self):
        url = "https://www.google.com/maps/place/Test/@24,91,14z/data=!1s0x123:0xabcd!8m2!3d24.123!4d90.122"
        self.assertEqual(parse_place(url), (24.123, 90.122))
        self.assertEqual(place_key(url), "0x123:0xabcd")
        self.assertIsNone(parse_place("https://www.google.com/maps/place/Test/@24,91,14z"))
        self.assertIsNone(parse_place("https://www.google.com/maps/search/test/@24,91,14z"))

    def test_limits(self):
        with self.assertRaises(ValueError):
            grid([(0, 0), (0, 10), (10, 10), (10, 0)], 100)
        with self.assertRaises(ValueError):
            grid([(0, 0), (0, 0), (0, 0)], 500)


class OfflineTests(unittest.TestCase):
    def test_frontend_and_estimates_without_database(self):
        with TestClient(create_app()) as client:
            self.assertIn("GeoScraper", client.get("/").text)
            self.assertEqual(client.post("/api/estimate", json=PAYLOAD).json()["queries"], 2)

    def test_connection_errors_do_not_expose_uri(self):
        with TestClient(create_app(Mock(side_effect=ValueError("secret://password")))) as client:
            response = client.get("/api/jobs")
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("password", response.text)

    def test_category_requires_explicit_mosque_label(self):
        results, counts = prepare_results([
            result(category=" mosque "), result(category="মসজিদ"),
            result(name="Mosque Road Store", category="Grocery store"), result(category=""),
            result(lat=24.003), result(category="Place of worship"),
        ], POLYGON)
        self.assertEqual([p["category"] for p in results], [" mosque ", "মসজিদ"])
        self.assertEqual(counts, {"filtered": 3, "outside": 1})

    def test_collector_uses_explicit_listing_category_and_pauses_on_access_restriction(self):
        browser = GoogleCollector(Path("unused"))
        page = Mock()
        page.url = "https://www.google.com/maps/place/Test/data=!1s0x123:0xabcd!8m2!3d24.001!4d90.001"
        page.locator.return_value.count.return_value = 0
        selectors = {"h1": "Mosque Road Store", 'button[jsaction*="pane.rating.category"]': "Grocery store"}
        with patch.object(browser, "info", side_effect=lambda page, selector: selectors.get(selector, "")):
            place = browser.read_listing(page, Mock())
        self.assertEqual(place.category, "Grocery store")
        self.assertEqual(prepare_results([place], POLYGON)[1]["filtered"], 1)
        page.goto.return_value.status = 429
        with self.assertRaises(CollectionPaused):
            browser.navigate(page, page.url, Mock(), 30000)
        page.url = "https://www.google.com/sorry/index"
        with self.assertRaises(CollectionPaused):
            browser.check(page, Mock())

    def test_snapshot_reads_wal_without_writing_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.sqlite"
            with closing(fixture_sqlite(path)):
                before = {file.name: file.read_bytes() for file in path.parent.iterdir()}
                snapshot = read_snapshot(path)
                after = {file.name: file.read_bytes() for file in path.parent.iterdir()}
            self.assertEqual(after, before)
        self.assertEqual(len(snapshot["jobs"]), 3)
        self.assertEqual(len(snapshot["queries"]), 4)
        self.assertEqual(len(snapshot["places"]), 3)


@unittest.skipUnless(TEST_URI, "Set GEOSCRAPER_TEST_MONGODB_URI to a disposable loopback replica set.")
class MongoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        uri = urlsplit(TEST_URI)
        if uri.scheme != "mongodb" or uri.hostname not in {"localhost", "127.0.0.1", "::1"} or "," in uri.netloc:
            raise ValueError("Tests may only connect to one loopback MongoDB server.")
        cls.mongo = MongoClient(TEST_URI, directConnection=True, tz_aware=True, serverSelectionTimeoutMS=4000)
        cls.addClassCleanup(cls.mongo.close)
        if not cls.mongo.admin.command("hello").get("setName"):
            raise ValueError("The test MongoDB server must be a replica set.")

    def setUp(self):
        self.database_name = "geoscraper_test_" + uuid4().hex
        self.store = MongoStore(self.mongo.get_database(self.database_name, write_concern=WriteConcern("majority")))
        self.store.initialize()
        self.addCleanup(self.mongo.drop_database, self.database_name)

    def app(self):
        def store():
            client = MongoClient(TEST_URI, directConnection=True, tz_aware=True, serverSelectionTimeoutMS=4000)
            return MongoStore(client.get_database(self.database_name, write_concern=WriteConcern("majority")))
        return TestClient(create_app(store))

    def make_job(self, mode="google", tasks=1):
        workspace = self.store.workspaces[mode]
        settings = {**PAYLOAD, "mode": mode}
        job = workspace.create_job(settings, [{"lat": 24.001, "lng": 90.001, "keyword": str(i), "done": False}
                                              for i in range(tasks)])
        return workspace, job["id"]

    def save(self, workspace, jid, token, task_index, places):
        task = workspace.jobs.find_one({"_id": jid})["tasks"][task_index]
        workspace.claim(jid, token, task_index, task)
        accepted, counts = prepare_results(places, POLYGON)
        workspace.complete(jid, token, task_index, accepted, counts)

    @staticmethod
    def wait_status(client, job_id, state):
        for _ in range(100):
            job = client.get(f"/api/jobs/{job_id}").json()
            if job["status"] == state:
                return job
            time.sleep(0.03)
        raise AssertionError(f"Expected {state}, got {job}")

    def test_two_clients_pause_and_resume_demo(self):
        entered, proceed = threading.Event(), threading.Event()

        def slow_sample(*args):
            entered.set()
            if not proceed.wait(5):
                raise RuntimeError("Test did not release the sample collector")
            return sample(*args)

        with self.app() as home, self.app() as office, patch("backend.worker.sample", side_effect=slow_sample):
            jid = home.post("/api/jobs", json={**PAYLOAD, "mode": "demo"}).json()["id"]
            path = f"/api/jobs/{jid}"
            self.assertEqual(home.post(path + "/resume", json={}).status_code, 200)
            self.assertTrue(entered.wait(3))
            self.assertEqual(office.post(path + "/resume", json={}).status_code, 409)
            self.assertEqual(office.post(path + "/pause", json={}).status_code, 200)
            proceed.set()
            paused = self.wait_status(office, jid, "paused")
            self.assertEqual(paused["completed"], 0)
            self.assertEqual(office.post(path + "/resume", json={}).status_code, 200)
            completed = self.wait_status(home, jid, "completed")
            self.assertEqual((completed["completed"], completed["collected"], completed["duplicates"]), (2, 1, 1))
            self.assertEqual(home.get(path + "/places").json()["total"], 1)
            self.assertIn("demo", home.get(path + "/export/csv").headers["content-disposition"])
            self.assertEqual(len(home.get(path + "/export/json").json()), 1)

    def test_atomic_lease_and_task_recovery(self):
        workspace, jid = self.make_job(tasks=2)
        barrier = threading.Barrier(2)

        def start(token):
            barrier.wait(timeout=3)
            return token, workspace.start(jid, token)

        with ThreadPoolExecutor(2) as pool:
            winners = [(token, job) for token, job in pool.map(start, ["home", "office"]) if job]
        self.assertEqual(len(winners), 1)
        token, job = winners[0]
        self.save(workspace, jid, token, 0, [result()])
        workspace.claim(jid, token, 1, job["tasks"][1])
        with self.assertRaises(LeaseLost):
            workspace.claim(jid, token, 1, job["tasks"][1])
        workspace.jobs.update_one({"_id": jid}, {"$set": {"lease_until": datetime(2000, 1, 1, tzinfo=timezone.utc)}})
        self.assertEqual(workspace.get_job(jid)["status"], "paused")
        recovered = workspace.start(jid, "replacement")
        self.assertEqual([task["done"] for task in recovered["tasks"]], [True, False])
        self.assertNotIn("current_task", recovered)
        workspace.claim(jid, "replacement", 1, recovered["tasks"][1])
        with self.assertRaises(LeaseLost):
            workspace.complete(jid, token, 1, [], {"outside": 0, "filtered": 0})
        workspace.finish(jid, token, "error", "Stale worker")
        self.assertEqual(workspace.get_job(jid)["status"], "running")
        with self.assertRaises(LeaseLost):
            workspace.claim(jid, "replacement", 0, recovered["tasks"][0])
        accepted, counts = prepare_results([result()], POLYGON)
        workspace.complete(jid, "replacement", 1, accepted, counts)
        workspace.finish(jid, "replacement", "completed", "Done")
        final = workspace.get_job(jid)
        self.assertEqual((final["completed"], final["collected"], final["duplicates"]), (2, 1, 1))

    def test_dedup_review_delete_and_exports_across_surveys(self):
        workspace, first = self.make_job()
        _, second = self.make_job()
        demo, demo_id = self.make_job("demo")
        for group, jid in ((workspace, first), (workspace, second), (demo, demo_id)):
            group.start(jid, jid)
        with ThreadPoolExecutor(2) as pool:
            futures = [
                pool.submit(self.save, workspace, first, first, 0, [result(source="a")]),
                pool.submit(self.save, workspace, second, second, 0,
                            [result(source="b", name="  FIXTURE mosque  ", lat=24.00112),
                             result(source="business", category="Restaurant")]),
            ]
            for future in futures:
                future.result(timeout=10)
        self.save(demo, demo_id, demo_id, 0, [result(source="a")])
        self.assertEqual(workspace.places.count_documents({}), 1)
        self.assertEqual(demo.places.count_documents({}), 1)
        self.assertEqual(workspace.get_job(second)["filtered"], 1)
        self.assertEqual(sum(workspace.get_job(jid)["duplicates"] for jid in (first, second)), 1)
        _, alias = self.make_job()
        workspace.start(alias, alias)
        self.save(workspace, alias, alias, 0, [result(source="b", name="Renamed", lat=24.0019)])
        self.assertEqual(workspace.get_job(alias)["duplicates"], 1)

        with self.app() as home, self.app() as office:
            def place(client, jid):
                return client.get(f"/api/jobs/{jid}/places").json()["items"][0]

            first_result, second_result = place(home, first), place(office, second)
            demo_result = place(home, demo_id)
            self.assertEqual(first_result["id"], second_result["id"])
            self.assertNotEqual(first_result["id"], demo_result["id"])
            self.assertEqual(home.get("/api/export/verified/json").json(), [])
            response = home.patch(f"/api/jobs/{demo_id}/places/{demo_result['id']}", json={"status": "verified"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(home.get("/api/export/verified/json").json(), [])

            path = f"/api/jobs/{first}/places/{first_result['id']}"
            self.assertEqual(home.patch(path, json={"status": "verified"}).status_code, 200)
            self.assertEqual(place(office, second)["review_status"], "verified")
            self.assertEqual(len(office.get("/api/export/verified/json").json()), 1)
            self.assertIn("'+0000", office.get("/api/export/verified/csv").text)
            self.assertEqual(home.patch(path, json={"status": "pending"}).status_code, 200)
            self.assertEqual(office.get("/api/export/verified/json").json(), [])
            self.assertEqual(home.delete(path).status_code, 200)
            self.assertEqual(office.get(f"/api/jobs/{second}/places").json()["total"], 0)
            self.assertEqual(office.get(f"/api/jobs/{demo_id}/places").json()["total"], 1)
            _, repeated = self.make_job()
            workspace.start(repeated, repeated)
            self.save(workspace, repeated, repeated, 0, [result(source="a")])
            self.assertEqual(office.get(f"/api/jobs/{repeated}/places").json()["total"], 0)

    def test_sqlite_migration_preserves_archives_checkpoints_and_reviews(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.sqlite"
            fixture_sqlite(path).close()
            original = path.read_bytes()
            snapshot = read_snapshot(path)
            migrate(snapshot, self.store)
            workspace = self.store.workspaces["google"]
            self.assertEqual(workspace.places.count_documents({}), 1)
            self.assertEqual(workspace.archive.count_documents({}), 2)
            self.assertEqual(self.store.workspaces["demo"].archive.count_documents({}), 1)
            jobs = {job["name"]: job for job in self.store.list_jobs()}
            job = jobs["Legacy 1"]
            self.assertEqual((job["status"], job["completed"], job["total"]), ("paused", 1, 2))
            self.assertEqual(jobs["Legacy 2"]["status"], "completed")
            item = workspace.survey_places(job["id"], 0, 10)["items"][0]
            self.assertEqual(item["review_status"], "pending")
            self.assertTrue(workspace.review(job["id"], item["id"], "verified"))
            migrate(read_snapshot(path), self.store)
            self.assertEqual(len(self.store.list_jobs()), 3)
            self.assertEqual(workspace.archive.count_documents({}), 2)
            self.assertEqual(len(list(workspace.verified())), 1)
            self.assertEqual(path.read_bytes(), original)
            archive = list(workspace.archive.find({}, sort=[("_id", 1)]))
            self.assertEqual([doc["sqlite_row"]["address"] for doc in archive],
                             ["Original address 1", "Original address 2"])

    def test_interrupted_migration_resumes_without_publishing_partial_survey(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.sqlite"
            fixture_sqlite(path).close()
            snapshot = read_snapshot(path)
        workspace = self.store.workspaces["google"]
        with patch.object(workspace.archive, "count_documents", side_effect=RuntimeError("Interrupted")):
            with self.assertRaises(RuntimeError):
                migrate(snapshot, self.store)
        self.assertEqual(self.store.list_jobs(), [])
        self.assertEqual(workspace.archive.count_documents({}), 1)
        migrate(snapshot, self.store)
        self.assertEqual(len(self.store.list_jobs()), 3)
        self.assertEqual(workspace.archive.count_documents({}), 2)
        self.assertEqual(workspace.places.count_documents({}), 1)


if __name__ == "__main__":
    unittest.main()
