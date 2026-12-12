"""Socket.IO: admins only. Candidates never open a socket; they use the HTTP API."""

from flask_login import current_user

from .extensions import socketio


@socketio.on("connect", namespace="/admin")
def admin_connect(auth=None):
    if not current_user.is_authenticated:
        raise ConnectionRefusedError("unauthorized")
