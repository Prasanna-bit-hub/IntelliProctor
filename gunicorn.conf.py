"""Gunicorn settings (production only; Gunicorn doesn't run on Windows).

Started with ``gunicorn -w 1 --threads 32 app:app``. One worker, because live updates and
rate limits are kept in that process's memory; threads, because each open admin
dashboard holds a WebSocket for as long as it stays open.
"""

import os

bind = f"0.0.0.0:{os.environ.get('PORT', '8000')}"


def post_worker_init(worker):
    """Runs in the worker, once the app is loaded and before it serves requests.

    Hosts such as Render start Gunicorn with --preload, which loads the app (and opens
    database connections) in the parent process. A connection must never be shared across
    a fork, so the worker starts with an empty pool. ``close=False`` leaves the parent's
    connections alone.
    """
    from intelliproctor import start_background_jobs
    from intelliproctor.extensions import db

    app = worker.wsgi
    with app.app_context():
        db.engine.dispose(close=False)
    start_background_jobs(app)
