"""Entry point.

Local dev:   python app.py            (Werkzeug + simple-websocket, http://127.0.0.1:5000)
Production:  gunicorn -w 1 --threads 32 app:app
"""

import os

from intelliproctor import create_app, start_background_jobs
from intelliproctor.extensions import socketio

app = create_app()

if __name__ == "__main__":
    start_background_jobs(app)
    socketio.run(
        app,
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "5000")),
        debug=os.environ.get("FLASK_DEBUG") == "1",
        use_reloader=False,
        allow_unsafe_werkzeug=True,  # local development only; production runs gunicorn
    )
