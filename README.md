# GeoScraper

GeoScraper runs React, Leaflet, FastAPI and Playwright on each computer. Both installations can share survey data through a free MongoDB Atlas cluster. The app serves its bundled frontend at `http://127.0.0.1:8765` and needs no hosted backend or paid API key. The browser profile stays in `data/browser-profile` on each computer. The map uses OpenStreetMap tiles for area selection. Live collection uses Google Maps in visible Chromium.

## Set up home and office

1. Create an [Atlas Free cluster](https://www.mongodb.com/docs/atlas/tutorial/deploy-free-tier-cluster/). Add the public IP addresses for home and office to the cluster project's IP access list. Create a database user with read and write access to the GeoScraper database. In Atlas, select **Connect → Drivers** and copy the Python connection string. [Atlas connection instructions](https://www.mongodb.com/docs/atlas/driver-connection/)
2. On each computer, copy [.env.example](.env.example) to `.env`. Set `GEOSCRAPER_MONGODB_URI` to the Atlas driver URI with your database credentials. Percent-encode reserved characters in the username or password. Set `GEOSCRAPER_MONGODB_DATABASE` to the same database name on both computers. The default is `geoscraper`. Keep `.env` private and outside any archive you share. [Atlas connection-string guidance](https://www.mongodb.com/docs/atlas/driver-connection/)
3. Install Python 3.10 or newer. On Windows, double-click `start-windows.bat`. On Linux or macOS, run `bash start-linux-mac.sh` from the project directory. The launcher installs the Python dependencies and Chromium. If Linux reports missing Chromium libraries, activate the virtual environment and run `python -m playwright install --with-deps chromium`.
4. Keep the launcher open while working. Use Ctrl+C to shut down the app. Open **Saved surveys** on either computer to confirm both show the same workspace.

## Migrate an existing SQLite database

1. Pause any running survey and close the old app. Keep its original `data/geoscraper.sqlite` and make a separate backup copy. If a nonempty `geoscraper.sqlite-wal` remains, keep it beside the backup using the same base filename. The migration reads committed records from both files when a WAL is present.
2. In the GeoScraper directory with the current Python dependencies installed, run a dry run against the backup. It checks SQLite integrity and reports survey, search checkpoint and result counts by source without contacting MongoDB.

   ```sh
   python -m backend.migrate_sqlite path/to/backup/geoscraper.sqlite
   ```

3. After reviewing the counts and configuring the destination in `.env`, run the import once. Keep the same backup for retries.

   ```sh
   python -m backend.migrate_sqlite path/to/backup/geoscraper.sqlite --apply
   ```

4. Compare **Saved surveys** and completed search counts against the dry run. The importer keeps each original result in a MongoDB archive and links the survey to its deduplicated catalog records, so the visible place count can be lower. Imported results without an existing review decision enter as **Pending**. Surveys interrupted in SQLite appear paused with their saved checkpoints.

The importer reads from a temporary copy and leaves the source files in place. Reapplying the same snapshot can finish an interrupted import and preserves any later collection or reviews. Import each distinct legacy database once. If both computers have copies of the same SQLite snapshot, run the import from either computer. Importing a newer snapshot of the same old database creates additional survey entries. Keep the SQLite backup for recovery, and use only the updated app for new shared collection after cutover.

## Collect, review and export

- Draw a rectangle with two clicks or a polygon with **Finish**. Pick a grid size and comma-separated keywords. The estimate includes all bounding rectangle cells. Results must have listing-specific coordinates inside the polygon.
- Use **Demo (synthetic test data)** to try the workflow. Demo surveys and results use separate MongoDB collections and have their own exports.
- For authorized Google Maps collection, the app opens a visible browser and pauses on verification challenges and access restrictions. It filters new results by the listing's displayed category. A category such as **Mosque**, **Masjid**, **মসজিদ** or **مسجد** is required. Listings with a missing or different category count under **Category filtered**. Address, phone and rating are best-effort.
- Click **Pause** or **Stop** from either computer. Once the status updates, open the saved survey on the other computer and click **Resume**. A survey has one active worker, and its searches have atomic claims. If a computer shuts down unexpectedly, the 90-second worker lease expires and the survey becomes resumable. An interrupted search may be retried. Completed searches stay checkpointed.
- The real catalog matches Google place identifiers or normalized names with latitude and longitude each within roughly 0.00013 degrees. A match shares one record across the surveys that found it. Identically named listings very close together can be treated as one place.
- Use **Verify** after checking a result. **Mark pending** reverses verification. **Delete** requires confirmation, removes the result from the linked surveys and exports, and retains a deletion marker so collection does not add it back.
- The buttons beside **Collected locations** export the selected survey's visible results. **All verified mosques** exports the shared, deduplicated set of verified real records as CSV or JSON. The CSV uses UTF-8 with a BOM for Bengali in Excel and escapes spreadsheet formula prefixes.

Google Maps terms govern automated collection and reuse. Obtain appropriate permission before running a real survey. Google Maps relevance ranking, page changes, and a strict category filter can affect coverage. Survey plans are capped at 1,000 searches. [Google Maps terms](https://www.google.com/help/terms_maps/)

## Development and testing

- Install Python dependencies with `python -m pip install -r requirements-dev.txt`. To rebuild the bundled frontend, run `npm ci` and `npm run build` from `frontend` using Node.js 22.12 or newer.
- Run `python -m unittest discover -s tests -v` for geometry, category filtering, migration dry-run and API configuration tests.
- For the MongoDB integration tests, run a disposable MongoDB 8 replica set bound to loopback. Set `GEOSCRAPER_TEST_MONGODB_URI` to its loopback URI and run the same command. The suite creates and removes randomly named synthetic databases and uses simulated collection.
- Run `python run.py` to start the app manually. `GEOSCRAPER_PORT` changes the local HTTP port, `GEOSCRAPER_DATA` changes the local data directory, and `GEOSCRAPER_CHROMIUM` can select an installed Chromium executable.
