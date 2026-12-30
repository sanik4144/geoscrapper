import os
import threading
import time
from uuid import uuid4

from pymongo.errors import PyMongoError

from .collector import CollectionPaused, GoogleCollector, sample
from .config import data_directory
from .places import prepare_results
from .storage import LeaseLost


class CollectionInterrupted(Exception):
    pass


class WorkerManager:
    """Protect this computer's Playwright profile and hand off work through MongoDB."""

    def __init__(self):
        self.lock = threading.Lock()
        self.shutdown = threading.Event()
        self.thread = None
        self.job_id = None

    def local_job(self):
        with self.lock:
            return self.job_id if self.thread and self.thread.is_alive() else None

    def start(self, workspace, job_id):
        with self.lock:
            if self.thread and self.thread.is_alive():
                return "This computer is already collecting a survey."
            token = uuid4().hex
            job = workspace.start(job_id, token)
            if not job:
                return "This survey is already running or cannot be resumed."
            self.job_id = job_id
            self.thread = threading.Thread(target=self.run, args=(workspace, job, token), daemon=True)
            self.thread.start()
        return None

    def close(self):
        self.shutdown.set()
        if self.thread:
            self.thread.join(timeout=3)

    def run(self, workspace, job, token):
        job_id = job["_id"]
        next_poll = next_renewal = 0

        def control(force=False):
            nonlocal next_poll, next_renewal
            if self.shutdown.is_set():
                raise CollectionInterrupted
            tick = time.monotonic()
            if force or tick >= next_poll:
                renew = tick >= next_renewal
                if workspace.worker_state(job_id, token, renew=renew) != "running":
                    raise CollectionInterrupted
                next_poll = tick + 0.75
                if renew:
                    next_renewal = tick + min(10, workspace.store.lease_seconds / 4)

        def collect(fetch):
            for index, task in enumerate(job["tasks"]):
                if task["done"]:
                    continue
                control(force=True)
                workspace.claim(job_id, token, index, task)
                results = fetch(task["lat"], task["lng"], job["size"], task["keyword"], control)
                control(force=True)
                accepted, counts = prepare_results(results, job["polygon"])
                workspace.complete(job_id, token, index, accepted, counts)
                for _ in range(12 if job["mode"] == "google" else 1):
                    control()
                    self.shutdown.wait(0.25)

        state, message = "completed", "All planned searches processed. Search coverage may vary."
        try:
            control(force=True)
            if job["completed"] < job["total"]:
                if job["mode"] == "demo":
                    collect(lambda lat, lng, size, keyword, control: sample(lat, lng, size, keyword))
                else:
                    profile = data_directory() / "browser-profile"
                    profile.mkdir(parents=True, exist_ok=True)
                    with GoogleCollector(profile, os.environ.get("GEOSCRAPER_CHROMIUM")) as browser:
                        collect(browser.collect)
        except CollectionInterrupted:
            state, message = "paused", "Progress saved."
        except LeaseLost:
            # This can also mean a pause/stop won the race with task commit.
            state, message = "paused", "Progress saved."
        except CollectionPaused as error:
            state, message = "paused", str(error)
        except PyMongoError:
            state, message = "error", "MongoDB was unavailable while collecting. Resume to continue."
        except Exception:
            state, message = "error", "Collection failed. Check that Chromium is installed and resume."
        try:
            workspace.finish(job_id, token, state, message)
        except PyMongoError:
            # A disconnected worker cannot release its lease. It will expire automatically.
            pass
