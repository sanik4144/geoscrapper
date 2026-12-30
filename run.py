import os
import threading
import webbrowser
import uvicorn

from backend.config import load_config

if __name__ == "__main__":
    load_config()
    port=int(os.environ.get("GEOSCRAPER_PORT","8765"))
    threading.Timer(1.2,lambda:webbrowser.open(f"http://127.0.0.1:{port}")).start()
    uvicorn.run("backend.main:app",host="127.0.0.1",port=port,log_level="info")
